"""Tuya child-device views and narrowly validated thermostat controls."""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import logging
import math
from pathlib import Path
import threading
import time
import requests

from .storage import protect as protect_windows, unprotect as unprotect_windows
from .operations import Operation

import os
GATEWAY = 'smartlife'
CLIENT_ID = os.getenv('TUYA_CLIENT_ID', '')
THERMOSTATS = {'wk', 'wkf'}
ALLOWED = {'temp_set', 'mode', 'switch', 'child_lock'}


class SmartLifeError(Exception):
    pass


def stamp():
    return datetime.now(timezone.utc).isoformat()


def public_id(device_id):
    return 'tuya-' + hashlib.sha256(device_id.encode()).hexdigest()[:16]


def specification(mapping, code):
    item = mapping.get(code)
    if not item:
        return None
    try:
        values = json.loads(item.get('values', '{}'))
        return {'type': item['type'], **values}
    except (ValueError, TypeError, KeyError):
        return None


def temperature(row, code):
    value = row.get('status', {}).get(code)
    spec = specification(row.get('status_range', {}), code)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not spec:
        return None
    return value / 10 ** spec.get('scale', 0)


def controls(row):
    if row.get('category') not in THERMOSTATS:
        return {}
    result = {}
    for code in ALLOWED:
        spec = specification(row.get('functions', {}), code)
        if not spec:
            continue
        if code == 'temp_set' and spec['type'] == 'Integer':
            scale = 10 ** spec.get('scale', 0)
            result[code] = {'type': 'number', 'min': spec['min'] / scale,
                            'max': spec['max'] / scale, 'step': spec['step'] / scale}
        elif code in {'switch', 'child_lock'} and spec['type'] == 'Boolean':
            result[code] = {'type': 'boolean'}
        elif code == 'mode' and spec['type'] == 'Enum':
            result[code] = {'type': 'enum', 'options': spec.get('range', [])}
    return result


def validate_command(row, payload):
    if not isinstance(payload, dict) or set(payload) != {'code', 'value'}:
        raise SmartLifeError('Choose one thermostat setting')
    code, value = payload['code'], payload['value']
    if not isinstance(code, str) or code not in controls(row):
        raise SmartLifeError('This control is not available for this device')
    spec = specification(row['functions'], code)
    if spec['type'] == 'Boolean':
        valid = type(value) is bool
    elif spec['type'] == 'Enum':
        valid = isinstance(value, str) and value in spec['range']
    else:
        valid = False
        try:
            if type(value) not in (int, float):
                raise ValueError()
            scaled = Decimal(str(value)) * Decimal(10) ** spec.get('scale', 0)
            valid = (scaled.is_finite() and scaled == scaled.to_integral_value()
                     and spec['min'] <= scaled <= spec['max']
                     and (scaled - spec['min']) % spec['step'] == 0)
            if valid:
                value = int(scaled)
        except (ValueError, InvalidOperation):
            pass
    if not valid:
        raise SmartLifeError('Choose a value within this thermostat’s supported range')
    return {'code': code, 'value': value}


class SmartLife:
    def __init__(self, root, manager_factory=None, pause=time.sleep):
        self.root = Path(root) / 'smart-life'
        self.lock = threading.RLock()
        self.busy = False
        self.cancel_event = threading.Event()
        self.worker = None
        self.operation = None
        self.error = None
        self.message = None
        self.outcome = {}
        self.progress = {}
        self.rows = []
        self.labels = {}
        self.checked_at = None
        self.manager_factory = manager_factory
        self.pause = pause
        for name, attr in [('inventory', 'rows'), ('labels', 'labels')]:
            try:
                setattr(self, attr, self._load(name))
            except (OSError, ValueError):
                pass
        self.checked_at = max((r.get('checked_at', '') for r in self.rows), default='') or None

    def _load(self, name):
        return json.loads(unprotect_windows((self.root / (name + '.dpapi')).read_bytes()))

    def _save(self, name, record):
        from .storage import atomic_write
        atomic_write(self.root / (name + '.dpapi'), protect_windows(json.dumps(record).encode()))

    def _manager(self):
        if self.manager_factory:
            return self.manager_factory()
        from tuya_sharing import Manager, SharingTokenListener
        # SDK debug/error messages can contain request URLs and session material.
        logging.getLogger('tuya_sharing').disabled = True
        record = self._load('account')
        from .cloud_transport import BoundedSession, validate_tuya_origin
        validate_tuya_origin(record['endpoint'])
        owner = self

        class Listener(SharingTokenListener):
            def update_token(self, info):
                record['token_info'] = info
                owner._save('account', record)

        manager = Manager(CLIENT_ID, record['user_code'], record['terminal_id'],
                          record['endpoint'], record['token_info'], Listener())
        manager.customer_api.session.close()
        manager.customer_api.session = BoundedSession({record['endpoint']}, self.operation, read_timeout=8)
        return manager

    def _read_call(self, function):
        """Retry only reads on transient transport errors; the shared deadline/budget stays finite."""
        for attempt in range(2):
            try:
                if self.operation: self.operation.check()
                return function()
            except (requests.Timeout, requests.ConnectionError):
                if attempt: raise
                self.pause(1)

    @staticmethod
    def _device_row(device, previous=None):
        row = {k: getattr(device, k, None) for k in ('id', 'name', 'category', 'online', 'sub', 'status')}
        now = stamp()
        row.update(checked_at=now, last_online_at=now if device.online else (previous or {}).get('last_online_at'))
        for field, attribute in [('functions','function'), ('status_range','status_range')]:
            row[field] = {k: {'type': v.type, 'values': v.values} for k,v in getattr(device,attribute,{}).items()}
        return row

    def _target_read(self, manager, private_id):
        devices = self._read_call(lambda: manager.device_repository.query_devices_by_ids([private_id]))
        matches = [d for d in devices if d.id == private_id]
        if len(matches) != 1: raise SmartLifeError('This thermostat could not be read. No change was sent.')
        row = self._device_row(matches[0], next((r for r in self.rows if r['id']==private_id),None))
        with self.lock:
            rows = [row if r['id']==private_id else r for r in self.rows]
            self._save('inventory', rows)
            self.rows = rows
        return row

    @staticmethod
    def _diagnostic(error):
        if isinstance(error, requests.Timeout): return 'read_timeout'
        if isinstance(error, requests.ConnectionError): return 'connection_failed'
        if isinstance(error, SmartLifeError): return 'validation_failed'
        code = getattr(error,'error_code',None)
        if isinstance(code,(str,int)) and str(code).isalnum() and len(str(code))<=32: return 'vendor_'+str(code)
        return 'operation_failed'

    def _read(self, manager):
        if self.operation:
            self.operation.check()
        self._read_call(manager.update_device_cache)
        # Retry reads only, for intermittently connected child devices.
        for _ in range(2):
            missing = [d.id for d in manager.device_map.values()
                       if d.category in THERMOSTATS and not d.online]
            if not missing:
                break
            self.pause(3)
            if self.operation:
                self.operation.check()
            for d in manager.device_repository.query_devices_by_ids(missing):
                manager.device_map[d.id] = d
        checked = stamp()
        previous = {r['id']: r for r in self.rows}
        rows = []
        for d in manager.device_map.values():
            row = {k: getattr(d, k, None) for k in ('id', 'name', 'category', 'online', 'sub', 'status')}
            row.update(checked_at=checked, last_online_at=checked if d.online else previous.get(d.id, {}).get('last_online_at'))
            for field, attribute in [('functions', 'function'), ('status_range', 'status_range')]:
                row[field] = {k: {'type': v.type, 'values': v.values}
                              for k, v in getattr(d, attribute, {}).items()}
            rows.append(row)
        with self.lock:
            self._save('inventory', rows)
            self.rows, self.checked_at = rows, checked

    def _row(self, identity):
        return next((r for r in self.rows if public_id(r['id']) == identity), None)

    def start(self, identity=None, payload=None, *, read_device=None):
        with self.lock:
            if self.busy:
                raise SmartLifeError('Wait for the current Smart Life check')
            if not (self.root / 'account.dpapi').is_file() and not self.manager_factory:
                raise SmartLifeError('Smart Life account is not linked')
            if read_device is not None and (identity is not None or payload is not None or not self._row(read_device)):
                raise SmartLifeError('Choose one known device to refresh')
            if identity:
                row = self._row(identity)
                if not row:
                    raise SmartLifeError('Unknown Smart Life device')
                command_payload = {k: v for k, v in payload.items() if k != 'expected'}
                if 'expected' in payload and (payload.get('code') != 'temp_set'
                        or type(payload['expected']) not in (int, float)
                        or not math.isfinite(payload['expected'])):
                    raise SmartLifeError('Expected target must be a finite number')
                validate_command(row, command_payload)
                if not row.get('online'):
                    raise SmartLifeError('Refresh and wait for this thermostat to come online')
            self.busy, self.error, self.message = True, None, None
            self.outcome = {}
            self.progress = {'device': identity or read_device, 'phase': 'checking'}
            self.operation = Operation()
            self.worker = threading.Thread(target=self._work, args=(identity, payload, read_device), daemon=True)
            self.worker.start()

    def cancel_operation(self):
        if self.operation:
            self.operation.cancelled.set()

    def _work(self, identity, payload, read_device=None):
        started_at = time.monotonic()
        sent = False
        accepted = False
        phase = 'checking'
        manager = None
        command_payload = {k: v for k, v in (payload or {}).items() if k != 'expected'}
        try:
            manager = self._manager()
            if identity:
                # Refresh capabilities and online status before any device write.
                saved = self._row(identity)
                if not saved: raise SmartLifeError('Unknown thermostat. No change was sent.')
                row = self._target_read(manager, saved['id'])
                if not row.get('online'):
                    raise SmartLifeError('Thermostat is offline; no command sent')
                command = validate_command(row, command_payload)
                if 'expected' in payload:
                    target = temperature(row, 'temp_set')
                    expected_target = payload['expected']
                    if (payload.get('code') != 'temp_set'
                            or type(expected_target) not in (int, float)
                            or not math.isfinite(expected_target)
                            or target is None or not math.isfinite(target)
                            or target != expected_target):
                        raise SmartLifeError('Thermostat target changed or could not be verified; no command sent')
                if self.cancel_event.is_set():
                    raise SmartLifeError('Service is shutting down; no command sent')
                if self.operation:
                    self.operation.check()
                if row.get('status',{}).get(command['code']) == command['value']:
                    self.message = 'Already set to the requested value.'
                    self.outcome = {'status':'verified','delivery':'not_sent','confirmation':'confirmed','message':self.message}
                    return
                phase = 'sending'
                self.progress = {'device': identity, 'phase': phase}
                sent = True
                # The SDK's send_commands discards the response. Use its same
                # authenticated POST so acceptance can be distinguished from an
                # uncertain delivery. This call is NEVER retried.
                reply = manager.customer_api.post('/v1.1/m/thing/'+saved['id']+'/commands', None, {'commands':[command]})
                accepted = isinstance(reply,dict) and reply.get('success') is True and reply.get('result') is not False
                phase = 'confirming'
                self.progress = {'device': identity, 'phase': phase}
                confirmed = False
                last_read_error = None
                for delay in (2,4,8):
                    self.pause(delay)
                    try:
                        row = self._target_read(manager, saved['id'])
                        confirmed = row.get('online') and row.get('status',{}).get(command['code']) == command['value']
                        if confirmed: break
                    except (requests.Timeout, requests.ConnectionError) as error:
                        last_read_error = self._diagnostic(error)
                        continue  # Confirmation reads only, never another POST.
                self.message = 'Setting confirmed' if confirmed else ('Change accepted; awaiting device confirmation. Refresh readings to check.' if accepted else 'Delivery could not be confirmed. Refresh readings before another change.')
                self.outcome = {'status':'verified' if confirmed else 'uncertain', 'delivery':'accepted' if accepted else 'unknown',
                                'confirmation':'confirmed' if confirmed else 'pending', 'message':self.message}
                if not confirmed and last_read_error: self.outcome['diagnostic'] = last_read_error
            else:
                if read_device:
                    saved=self._row(read_device)
                    if not saved: raise SmartLifeError('Unknown device to refresh')
                    self._target_read(manager,saved['id'])
                else: self._read(manager)
                self.outcome = {'status':'completed','message':'Readings refreshed.'}
        except SmartLifeError as error:
            self.error = str(error) if not sent else 'Change acceptance or confirmation could not be verified. Refresh readings before another change.'
            self.outcome = {'status':'uncertain' if sent else 'failed','delivery':'accepted' if accepted else 'unknown' if sent else 'not_sent',
                            'confirmation':'unavailable','phase':phase,'diagnostic':self._diagnostic(error),'message':self.error}
        except Exception as error:
            rejected = sent and phase=='sending' and getattr(error,'error_code',None) is not None
            self.error = ('Change accepted; confirmation is unavailable. Refresh readings to check.' if accepted else
                          'The cloud rejected the request. Refresh readings before trying again.' if rejected else
                          'Delivery is unknown. Refresh readings before another change.' if sent else
                          'The cloud read failed. No change was sent.' if identity else 'Readings could not be refreshed. Previous readings retained.')
            self.outcome = {'status':'failed' if rejected else 'uncertain' if sent else 'failed','delivery':'accepted' if accepted else 'rejected' if rejected else 'unknown' if sent else 'not_sent',
                            'confirmation':'unavailable','phase':phase,'diagnostic':self._diagnostic(error),'message':self.error}
        finally:
            if manager is not None:
                remaining=getattr(manager.customer_api.session,'remaining_requests',None)
                if type(remaining) is int: self.outcome['request_count']=100-remaining
            self.outcome['elapsed_seconds']=round(time.monotonic()-started_at,2)
            if manager is not None and not self.manager_factory:
                manager.customer_api.session.close()
            try:
                history = self._load('operation-log')
            except (OSError,ValueError): history = []
            if not isinstance(history,list): history = []
            try: self._save('operation-log', (history+[{'at':stamp(),'device':identity,**self.outcome}])[-100:])
            except (OSError,ValueError): pass
            with self.lock:
                self.progress = {}
                self.busy = False

    def rename(self, identity, name):
        with self.lock:
            if not self._row(identity) or not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
                raise SmartLifeError('Enter a device name')
            self.labels[identity] = name.strip()
            self._save('labels', self.labels)

    def state(self):
        with self.lock:
            gateways = [r for r in self.rows if r.get('category') in {'wg', 'wg2'}]
            devices = []
            # This installation has one verified physical Tuya gateway. Do not
            # guess parentage if additional gateways are added later.
            if len(gateways) == 1:
                for row in self.rows:
                    if row in gateways or not row.get('sub'):
                        continue
                    status = row.get('status', {})
                    identity = public_id(row['id'])
                    kind = 'smartbutton'
                    temperature_code = 'temp_current'
                    if row['category'] in THERMOSTATS:
                        kind = 'thermostat'
                    elif row['category'] == 'wsdcg':
                        kind = 'temperature_sensor'
                        temperature_code = 'va_temperature'
                    devices.append({'id': identity, 'name': self.labels.get(identity, row['name']),
                        'observed_name': row['name'], 'kind': kind,
                        'parent': GATEWAY, 'smartlife': True, 'managed': False,
                        'status': 'seen' if row.get('online') else 'offline', 'online': bool(row.get('online')),
                        'connection': 'Zigbee', 'category': row['category'],
                        'temperature': temperature(row, temperature_code), 'target': temperature(row, 'temp_set'),
                        'battery': status.get('battery_percentage'), 'mode': status.get('mode'),
                        'power': status.get('switch'), 'child_lock': status.get('child_lock'),
                        'valve': status.get('valve_state'), 'heating': status.get('work_state'),
                        'checked_at': row.get('checked_at'), 'last_seen': row.get('last_online_at'),
                        'controls': controls(row), 'addresses': [], 'observed_macs': []})
            return {'linked': (self.root / 'account.dpapi').is_file(), 'busy': self.busy,
                    'error': self.error, 'message': self.message, 'checked_at': self.checked_at,
                    'outcome': dict(self.outcome), 'progress': dict(self.progress),
                    'gateway': GATEWAY, 'devices': devices}
