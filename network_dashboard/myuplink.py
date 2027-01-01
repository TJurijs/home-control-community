"""Finite myUplink reads and owner-applied curve controls; Windows protected secrets."""
from datetime import datetime, timezone
import json
import threading
import time
import hashlib
from urllib.parse import quote

import requests

from .storage import protect as protect_windows, unprotect as unprotect_windows
from .heating_curves import model as curve_model
from .operations import Operation
from .alarm_reset import reset_metadata

BASE = 'https://api.myuplink.com'
CURVES = {1: {'name': 'Radiators', 'slope': '47007', 'offset': '47011', 'target': '43009'},
          2: {'name': 'Floors', 'slope': '47006', 'offset': '47010', 'target': '43008'}}


class MyUplinkError(Exception):
    pass


class MyUplinkThrottle(MyUplinkError):
    def __init__(self, seconds):
        super().__init__('myUplink rate limit reached. Try again later.')
        self.seconds = seconds


class MyUplink:
    def __init__(self, root):
        self.folder = root / 'myuplink'
        self.lock = threading.Lock()
        self.busy = False
        self.cancel_event = threading.Event()
        self.worker = None
        self.operation = None
        self.read_token = None
        self.read_token_until = 0
        self.read_token_credentials = None
        self.alarm_operation = None
        self.vendor_backoff_until = 0
        self.result = {'status': 'not_connected', 'devices': []}
        self.history = []
        try:
            self.result = json.loads(unprotect_windows((self.folder / 'last-read.dpapi').read_bytes()))
            self.history = json.loads(unprotect_windows((self.folder / 'history.dpapi').read_bytes()))
        except (OSError, ValueError):
            pass
        if self.result.get('devices') and not self.history:
            self._remember(self.result)

    def _save(self, name, record):
        encrypted = protect_windows(json.dumps(record).encode())
        from .storage import atomic_write
        atomic_write(self.folder / name, encrypted)

    def state(self):
        with self.lock:
            return {**self.result, 'busy': self.busy,
                    'saved': (self.folder / 'client.dpapi').is_file()}

    def start(self, credentials=None, change=None):
        with self.lock:
            if self.busy:
                raise MyUplinkError('A myUplink check is already running.')
            if credentials is not None:
                if (not isinstance(credentials, dict) or set(credentials) != {'client_id', 'client_secret'}
                    or any(not isinstance(v, str) or not 1 <= len(v) <= 4096
                           or any(ord(c) < 32 for c in v) for v in credentials.values())):
                    raise MyUplinkError('Enter the Client Identifier and Client Secret.')
                self._save('client.dpapi', credentials)
            if not (self.folder / 'client.dpapi').is_file():
                raise MyUplinkError('Save your application credentials first.')
            if change is not None:
                if (not isinstance(change, dict) or set(change) != {'circuit', 'field', 'value', 'expected'}
                    or type(change['circuit']) is not int or change['circuit'] not in CURVES
                    or change['field'] not in {'slope', 'offset'}
                    or type(change['value']) is not int or type(change['expected']) not in (int, float)):
                    raise MyUplinkError('Choose a circuit slope or offset and an integer value.')
                limits = (0, 15) if change['field'] == 'slope' else (-10, 10)
                if not limits[0] <= change['value'] <= limits[1]:
                    raise MyUplinkError('The selected value is outside the supported range.')
            self.busy = True
            self.result.pop('change_outcome', None)
            self.result = {**self.result, 'status': 'checking', 'message': 'Reading myUplink…'}
            self.operation = Operation()
            self.worker = threading.Thread(target=self._run, args=(change,), daemon=True)
            self.worker.start()

    def cancel_operation(self):
        if self.operation:
            self.operation.cancelled.set()

    @staticmethod
    def _json(session, method, path, **kwargs):
        # Fixed vendor origin; redirects cannot carry credentials elsewhere.
        response = session.request(method, BASE + path, timeout=(5, 15),
                                   allow_redirects=False, **kwargs)
        try:
            if response.status_code != 200:
                if response.status_code == 401:
                    raise MyUplinkError('myUplink rejected the application credentials or access token.')
                if response.status_code == 403:
                    raise MyUplinkError('myUplink denied read access to this equipment.')
                if response.status_code == 429:
                    raw = response.headers.get('Retry-After', '600')
                    try: seconds = max(300, min(86400, int(raw)))
                    except (TypeError, ValueError):
                        try:
                            from email.utils import parsedate_to_datetime
                            seconds = max(300, min(86400, int(parsedate_to_datetime(raw).timestamp()-time.time())))
                        except (TypeError, ValueError, OverflowError): seconds = 600
                    raise MyUplinkThrottle(seconds)
                raise MyUplinkError('myUplink request failed (HTTP %s).' % response.status_code)
            if len(response.content) > 2_000_000:
                raise MyUplinkError('myUplink response exceeded the inventory limit.')
            return response.json()
        finally:
            response.close()

    def _authorize(self, session, credentials, write=False):
        if time.monotonic() < self.vendor_backoff_until:
            raise MyUplinkThrottle(int(self.vendor_backoff_until - time.monotonic()) + 1)
        scopes = {'READSYSTEM', 'WRITESYSTEM'} if write else {'READSYSTEM'}
        identity = hashlib.sha256(json.dumps(credentials, sort_keys=True).encode()).digest()
        if not write and self.read_token and self.read_token_credentials == identity and time.monotonic() < self.read_token_until:
            session.headers.update({'Authorization': 'Bearer ' + self.read_token,
                                    'Accept': 'application/json', 'Accept-Language': 'en-US'})
            return
        token = self._json(session, 'POST', '/oauth/token', data={
            'grant_type': 'client_credentials', 'scope': ' '.join(sorted(scopes)), **credentials})
        if not isinstance(token.get('access_token'), str) or not token['access_token']:
            raise MyUplinkError('myUplink did not return an access token.')
        granted = token.get('scope')
        if granted and (set(granted.split()) - scopes or write and 'WRITESYSTEM' not in granted.split()):
            raise MyUplinkError('myUplink granted unexpected permissions; no equipment was read.')
        session.headers.update({'Authorization': 'Bearer ' + token['access_token'],
                                'Accept': 'application/json', 'Accept-Language': 'en-US'})
        if not write:
            self.read_token = token['access_token']
            self.read_token_credentials = identity
            lifetime = token.get('expires_in', 0)
            self.read_token_until = time.monotonic() + max(0, min(86400, lifetime)-60) if type(lifetime) in (int, float) else 0

    def check_alarms(self):
        """Read inventory connection and active alarms only; never points/history/writes.

        The same busy gate as full reads/writes prevents token and connector races.
        A rejected/expired cached token is discarded for the next scheduled poll;
        no request is replayed in this poll.
        """
        from .cloud_transport import BoundedSession
        with self.lock:
            if self.busy:
                return None
            self.busy = True
        result = {'status': 'unknown', 'alarms_status': 'unknown'}
        try:
            credentials = json.loads(unprotect_windows((self.folder / 'client.dpapi').read_bytes()))
            self.alarm_operation = Operation(seconds=60)
            with BoundedSession({BASE}, self.alarm_operation, max_requests=10) as session:
                self._authorize(session, credentials)
                inventory = self._json(session, 'GET', '/v2/systems/me', params={'page': 1, 'itemsPerPage': 100})
                systems = inventory.get('systems')
                if not isinstance(systems, list) or len(systems) > 100 or inventory.get('numItems', len(systems)) > len(systems):
                    raise MyUplinkError('Incomplete cloud inventory.')
                matches = [(s, d) for s in systems for d in s.get('devices', [])
                           if (d.get('name') or (d.get('product') or {}).get('name') or d.get('productName')) == 'SHK200S']
                if len(matches) != 1:
                    raise MyUplinkError('Cannot identify exactly one pump.')
                system, device = matches[0]
                sid, did = system.get('systemId') or system.get('id'), device.get('id')
                if not isinstance(sid, str) or not sid or not isinstance(did, str) or not did:
                    raise MyUplinkError('Incomplete pump identity.')
                result.update(status='ok', connection_state=device.get('connectionState', 'Unknown'))
                data = self._json(session, 'GET', '/v2/systems/' + quote(sid, safe='') + '/notifications/active',
                                  params={'page': 1, 'itemsPerPage': 100})
                items = data.get('notifications')
                if not isinstance(items, list) or len(items) > 100:
                    raise MyUplinkError('Incomplete active alarm list.')
                complete = data.get('numItems', len(items)) <= len(items)
                rows = []
                for a in items:
                    if not isinstance(a, dict) or not a.get('deviceId'):
                        raise MyUplinkError('Unidentified active alarm.')
                    if a['deviceId'] != did:
                        continue
                    if not isinstance(a.get('id'), str) or not a['id']:
                        raise MyUplinkError('Missing alarm occurrence identifier.')
                    rows.append({k: str(a.get(k) if a.get(k) is not None else '')[:1500 if k == 'description' else 500]
                                 for k in ('id', 'alarmNumber', 'severity', 'status', 'createdDatetime', 'header', 'description')})
                result.update(alarms_status='ok' if complete else 'unknown', items=rows)
        except MyUplinkThrottle as error:
            result['retry_after'] = error.seconds
            self.vendor_backoff_until = time.monotonic() + error.seconds
        except Exception:
            self.read_token = None
            self.read_token_until = 0
        finally:
            with self.lock:
                self.busy = False
                self.alarm_operation = None
        return result

    def _read(self, session, credentials, authorized=False):
        if not authorized:
            self._authorize(session, credentials)
        systems = self._json(session, 'GET', '/v2/systems/me', params={'page': 1, 'itemsPerPage': 100})
        devices = []
        alarms=[];alarm_history=[];alarms_ok=True;history_ok=True
        for system in (systems.get('systems') or []):
            system_id=system.get('systemId') or system.get('id')
            if isinstance(system_id,str) and system_id:
                try:
                    notifications=self._json(session,'GET','/v2/systems/'+quote(system_id,safe='')+'/notifications/active',params={'page':1,'itemsPerPage':100})
                    items=notifications.get('notifications') if isinstance(notifications,dict) else None
                    if not isinstance(items,list):raise MyUplinkError('Unexpected alarm response.')
                    for item in items[:20]:
                        if not isinstance(item,dict):continue
                        alarms.append({k:item.get(k) for k in ('id','alarmNumber','deviceId','severity','status','createdDatetime','header','description')})
                    if notifications.get('numItems',len(items))>min(20,len(items)):alarms_ok=False
                except (MyUplinkError,ValueError,TypeError):alarms_ok=False
                try:
                    past=self._json(session,'GET','/v2/systems/'+quote(system_id,safe='')+'/notifications',params={'page':1,'itemsPerPage':50})
                    if not isinstance(past,dict) or not isinstance(past.get('notifications'),list):raise MyUplinkError('Unexpected alarm history.')
                    alarm_history.extend(item for item in past['notifications'][:50] if isinstance(item,dict))
                except (MyUplinkError,ValueError,TypeError):history_ok=False
            else:alarms_ok=False
            for device in (system.get('devices') or []):
                device_id = device.get('id')
                if not isinstance(device_id, str) or not device_id or len(devices) >= 20:
                    continue
                points = self._json(session, 'GET', '/v2/devices/' + quote(device_id, safe='') + '/points')
                if not isinstance(points, list):
                    raise MyUplinkError('myUplink returned an unexpected measurements format.')
                fields = ('parameterId', 'parameterName', 'parameterUnit', 'value', 'strVal',
                          'timestamp', 'writable', 'category', 'minValue', 'maxValue', 'stepValue')
                product = device.get('product') or {}
                devices.append({'id': device_id, 'name': device.get('name') or product.get('name') or device.get('productName') or device_id,
                                'firmware': device.get('currentFwVersion'),
                                'connection_state': device.get('connectionState'),
                                'system': system.get('name'),
                                'points': [{k: p[k] for k in fields if k in p} for p in points if isinstance(p, dict)]})
        pump_ids={d['id'] for d in devices if d.get('name')=='SHK200S'}
        alarms_ok=alarms_ok and len(pump_ids)==1 and not any(not a.get('deviceId') for a in alarms)
        def alarm_rows(rows):
            output=[]
            for item in rows:
                if item.get('deviceId') not in pump_ids:continue
                output.append({k:(str(item.get(k) or '')[:1500 if k=='description' else 500]) if k in {'id','header','description','createdDatetime','status'} else item.get(k)
                    for k in ('id','alarmNumber','severity','status','createdDatetime','header','description')})
            return output[:20]
        return {'status': 'connected' if devices else 'no_devices', 'devices': devices,
                'pump_alarms':{'status':'ok' if alarms_ok else 'unknown','checked_at':datetime.now(timezone.utc).isoformat(),
                    'items':alarm_rows(alarms),'history':alarm_rows(alarm_history),'history_status':'ok' if history_ok else 'unknown',
                    **reset_metadata(alarm_rows(alarms),alarms_ok)},
                'checked_at': datetime.now(timezone.utc).isoformat(),
                'message': 'Read completed.' if devices else 'Login succeeded, but this account has no API-visible devices.'}

    def _change(self, session, credentials, change):
        self._authorize(session, credentials, write=True)
        before = self._read(session, credentials, authorized=True)
        matching = [d for d in before['devices'] if d.get('name') == 'SHK200S']
        if len(matching) != 1:
            raise MyUplinkError('Could not select exactly one SHK200S. Nothing was changed.')
        device = matching[0]
        if device.get('connection_state') != 'Connected':
            raise MyUplinkError('The pump is not connected; no command sent.')
        parameter = CURVES[change['circuit']][change['field']]
        point = next((p for p in device['points'] if p['parameterId'] == parameter), None)
        if not point or point.get('writable') is not True:
            raise MyUplinkError('The pump did not mark this setting writable. Nothing was changed.')
        if point.get('value') != change['expected']:
            raise MyUplinkError('This setting changed since your last read. Refresh before applying.')
        value = change['value']
        if value == point['value']:
            return before
        if (point.get('minValue') is not None and value < point['minValue']
            or point.get('maxValue') is not None and value > point['maxValue']):
            raise MyUplinkError('The pump reports a narrower allowed range. Nothing was changed.')
        step = point.get('stepValue')
        if step and abs((value - (point.get('minValue') or 0)) / step - round((value - (point.get('minValue') or 0)) / step)) > 1e-7:
            raise MyUplinkError('The value does not match the pump’s setting step.')
        audit = {'at': datetime.now(timezone.utc).isoformat(), 'device': device['id'],
                 'parameter': parameter, 'before': point['value'], 'requested': value,
                 'status': 'prepared; delivery not yet confirmed'}
        name = 'change-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f') + '.dpapi'
        self._save(name, audit)
        if self.cancel_event.is_set():
            audit['status'] = 'cancelled before dispatch'
            self._save(name, audit)
            raise MyUplinkError('Service is shutting down; no change was sent.')
        if self.operation:
            self.operation.check()
        path = '/v2/devices/' + quote(device['id'], safe='') + '/points'
        delivery = 'unknown'
        try:
            reply = self._json(session, 'PATCH', path, json={parameter: str(value)})
            audit['acknowledgement'] = reply.get(parameter) if isinstance(reply, dict) else None
            if audit['acknowledgement'] == 'modified':
                delivery = 'accepted'
        except MyUplinkThrottle as error:
            self.vendor_backoff_until = time.monotonic() + error.seconds
        except (MyUplinkError, requests.RequestException, OSError, ValueError):
            pass  # The write may have reached the pump. Only read from here.

        actual = None
        for delay in (0, 2, 5):
            if (time.monotonic() < self.vendor_backoff_until or self.cancel_event.wait(delay)
                or (self.operation and self.operation.cancelled.is_set())):
                break
            try:
                points = self._json(session, 'GET', path)
            except MyUplinkThrottle as error:
                self.vendor_backoff_until = time.monotonic() + error.seconds
                break
            except (MyUplinkError, requests.RequestException, OSError, ValueError):
                continue
            if not isinstance(points, list):
                continue
            reported = next((p for p in points if isinstance(p, dict) and p.get('parameterId') == parameter), {})
            if type(reported.get('value')) not in (int, float):
                continue
            actual = reported['value']
            point['value'] = actual
            if isinstance(reported.get('timestamp'), str):
                point['timestamp'] = reported['timestamp']
            if actual == value:
                break
        verified = actual == value
        audit['readback'] = actual
        audit['status'] = 'verified' if verified else 'not yet confirmed'
        self._save(name, audit)
        latest = f'myUplink last reported {actual:g}.' if actual is not None else 'No new value was available.'
        setting = f'{value:+d}' if change['field'] == 'offset' else str(value)
        message = (f'{change["field"].capitalize()} {setting} confirmed by readback.' if verified else
                   f'Requested {change["field"]} {setting}. {latest} Check the setting again before making another change.')
        before['message'] = message
        before['change_outcome'] = {'status':'verified' if verified else 'uncertain',
                                    'delivery':delivery,'readback':actual,'message':message}
        return before

    def _remember(self, result):
        for device in result.get('devices', []):
            points = {p['parameterId']: p for p in device['points']}
            outside = points.get('40004', {})
            for circuit, config in CURVES.items():
                target = points.get(config['target'], {})
                if outside.get('value') is None or target.get('value') is None:
                    continue
                sample = {'circuit': circuit, 'outside': outside['value'], 'target': target['value'],
                          'outside_at': outside.get('timestamp'), 'target_at': target.get('timestamp'),
                          'slope': points.get(config['slope'], {}).get('value'),
                          'offset': points.get(config['offset'], {}).get('value')}
                average = points.get('40067', {})
                sample.update({'curve_outside': average.get('value'),
                               'curve_outside_at': average.get('timestamp'),
                               'settings_at': max(points.get(config['slope'], {}).get('timestamp') or '',
                                                  points.get(config['offset'], {}).get('timestamp') or ''),
                               'calibration_safe': points.get('47393' if circuit == 1 else '47394', {}).get('value') == 0
                                                   and points.get('47028', {}).get('value') == 0})
                if sample not in self.history:
                    self.history.append(sample)
        self.history = self.history[-1000:]
        self._save('history.dpapi', self.history)

    def cards(self):
        with self.lock:
            result = self.result
            device = next((d for d in result.get('devices', []) if d.get('name') == 'SHK200S'), None)
            if not device:
                return []
            points = {p['parameterId']: p for p in device['points']}
            frequency = points.get('44701', {})
            defrost = any(points.get(key, {}).get('value') == 1 for key in ('44689', '44703'))
            operating = {'mode': 'Defrosting' if defrost else points.get('49994', {}).get('strVal') or 'Not reported',
                         'frequency': frequency.get('value'), 'timestamp': frequency.get('timestamp')}
            common = {'parent': 'heat-pump', 'heatpump_child': True, 'status': 'seen',
                      'checked_at': result.get('checked_at'), 'online': device.get('connection_state') == 'Connected'}
            cards = []
            for circuit, config in CURVES.items():
                settings = {field: points.get(config[field], {}) for field in ('slope', 'offset')}
                cards.append({**common, 'id': 'pump-circuit-' + str(circuit), 'kind': 'heatingcurve',
                              'name': config['name'], 'circuit': circuit, 'settings': settings,
                              'target': points.get(config['target'], {}),
                              'outside': points.get('40004', {}),
                              'curve_outside': points.get('40067', {}),
                              'supply': points.get('40071' if circuit == 1 else '40007', {}),
                              'return': points.get('40152' if circuit == 1 else '40129', {}),
                              'sensor_assignment': 'External BT25 / BT71; radiator assignment unverified' if circuit == 1 else 'Floor circuit EP21-BT2 / EP21-BT3',
                              'operating': operating,
                              'curve_model': curve_model(circuit, settings['slope'].get('value'),
                                                         settings['offset'].get('value'),
                                                         [p for p in self.history if p['circuit'] == circuit]),
                              'samples': [p for p in self.history if p['circuit'] == circuit
                                          and p['slope'] == settings['slope'].get('value')
                                          and p['offset'] == settings['offset'].get('value')]})
            cards.append({**common, 'id': 'pump-outdoor', 'kind': 'outdoor', 'name': 'Outdoor',
                          'temperature': points.get('40004', {}).get('value'),
                          'reported_at': points.get('40004', {}).get('timestamp')})
            configured = {p.get('strVal', '').strip() for key, p in points.items()
                          if key in {str(v) for v in range(48650, 48658)} and p.get('strVal', '').strip() in {'L1', 'L2', 'L3'}}
            compressor_phase = next(iter(configured)) if len(configured) == 1 else None
            cards.append({**common, 'id': 'pump-electrical', 'kind': 'electrical', 'name': 'Electrical load',
                          'scope': 'Reported phase sensors · verify wiring',
                          'total_power': points.get('32486', {}),
                          'configured_limit': points.get('48846', {}),
                          'compressor_phase': compressor_phase,
                          'phases': [{'phase': phase, 'sensor': 'BE'+str(i),
                                      'role': 'compressor' if phase == compressor_phase else 'heater' if compressor_phase else 'unknown',
                                      'reading': points.get(key, {})}
                                     for i, (phase, key) in enumerate([('L1', '40083'), ('L2', '40081'), ('L3', '40079')], 1)]})
            return cards

    def _run(self, change=None):
        try:
            credentials = json.loads(unprotect_windows((self.folder / 'client.dpapi').read_bytes()))
            from .cloud_transport import BoundedSession
            with BoundedSession({BASE}, self.operation) as session:
                result = self._change(session, credentials, change) if change else self._read(session, credentials)
            self._remember(result)
            self._save('last-read.dpapi', result)
        except MyUplinkError as error:
            result = {**self.result, 'status': 'error', 'message': str(error)}
            if change:
                result['change_outcome'] = {'status':'failed','delivery':'not_sent','message':str(error)}
        except Exception:
            result = {**self.result, 'status': 'error', 'message': 'The read stopped. Credentials remain saved; no automatic retry.'}
        finally:
            with self.lock:
                self.result = result
                self.busy = False
