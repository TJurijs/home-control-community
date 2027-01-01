"""Transport-independent application services. No HTTP listeners or SSH setup."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import os
import re
import threading
import time

from .smartlife import SmartLife, SmartLifeError
from .myuplink import MyUplink, MyUplinkError, CURVES
from .solarman import DEVICE as SOLAR_DEVICE, Solarman, SolarBusy, SolarError
from .telemetry import Telemetry
from .instance_lock import DataDirectoryLock


class RuntimeActionError(Exception):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


class HomeRuntime:
    def __init__(self, root, local_devices=False, allow_controls=False, management_origin=None):
        self.root = root
        if local_devices or management_origin: raise ValueError('This edition has no router access.')
        self.directory_lock = DataDirectoryLock(root)
        try:
            self.local_devices = local_devices
            self.allow_controls = allow_controls
            self.management_origin = management_origin
            self.smartlife = SmartLife(root)
            self.myuplink = MyUplink(root)
            self.solarman = Solarman(root)
            self.telemetry = Telemetry(root / 'telemetry.sqlite3')
            self.action_lock = threading.Lock()
            self.collector = None
            self.alarm_monitor = None
            self.closing = threading.Event()
        except Exception:
            self.directory_lock.close()
            raise

    def state(self):
        from .freshness import annotate
        current = {'collection': {'interval_seconds': self.collector.interval if self.collector else 1800}}
        graph = {'nodes': [], 'edges': []}
        pump = self.myuplink.state()
        matching = [d for d in pump.get('devices', []) if d.get('name') == 'SHK200S']
        if len(matching) == 1:
            graph['nodes'].append({'id':'heat-pump', 'name':'Heat pump', 'kind':'heatpump',
                                   'checked_at':pump.get('checked_at'),
                                   'online':matching[0].get('connection_state')=='Connected'})
        smartlife = self.smartlife.state()
        graph['nodes'].extend(smartlife['devices'])
        graph['edges'].extend({'from': n['parent'], 'to': n['id'], 'uncertain': not n['online']}
                              for n in smartlife['devices'])
        cards = deepcopy(self.myuplink.cards()) if len(matching) == 1 else []
        if not self.allow_controls:
            for device in smartlife['devices']:
                device['controls'] = {}
            for card in cards:
                for setting in card.get('settings', {}).values():
                    setting['writable'] = False
        graph['nodes'].extend(cards)
        for node in graph['nodes']:
            if node in smartlife['devices'] or node in cards:
                annotate(node, current['collection']['interval_seconds'] * 3)
        graph['edges'].extend({'from': 'heat-pump', 'to': n['id'], 'uncertain': False} for n in cards)
        solar_state = {}
        if getattr(self, 'solarman', None):
            solar_state = self.solarman.state()
            solar = self.solarman.node()
            if solar:
                annotate(solar, max(1800, current['collection']['interval_seconds'] * 3))
                inverters = [node['id'] for node in graph['nodes'] if node.get('kind') == 'inverter']
                if len(inverters) == 1:
                    solar['parent'] = inverters[0]
                graph['nodes'].append(solar)
                graph['edges'].append({'from': solar['parent'], 'to': solar['id'], 'uncertain': False})
        return {**current, 'generated_at':datetime.now(timezone.utc).isoformat(), 'graph': graph, 'smartlife': smartlife,
                'solarman': solar_state,
                'myuplink': {k: v for k, v in self.pump_state().items() if k != 'devices'},
                'alarm_monitoring': self.alarm_monitor.store.state() if getattr(self, 'alarm_monitor', None) else {},
                'deployment': {'controls_enabled': self.allow_controls},
                'automatic_polling': self.collector is not None}

    def history(self, device, metric=None, limit=100):
        return self.telemetry.history(device, metric, limit)

    def refresh_solar(self, credentials=None):
        try:
            readings = self.solarman.collect(credentials)
        except SolarBusy:
            raise
        except SolarError:
            if credentials is None:
                self.telemetry.source_result('solarman', False, 1800)
            raise
        if readings is not None:
            self.telemetry.capture({}, {}, solar=readings)
            self.telemetry.source_result('solarman', True, 1800)
        return readings is not None

    def pump_state(self):
        state = self.myuplink.state()
        if getattr(self, 'alarm_monitor', None):
            fast = self.alarm_monitor.store.state()
            state['pump_alarms'] = {**state.get('pump_alarms', {}), **fast}
        from .alarm_reset import reset_metadata
        alarms=state.get('pump_alarms',{})
        state['pump_alarms']={**alarms,**reset_metadata(alarms.get('items',[]),alarms.get('status')=='ok')}
        return state

    def alerts(self):
        expected = []
        if self.collector:
            if self.myuplink.state().get('saved'):
                expected.append('myuplink')
            if self.smartlife.state().get('linked'):
                expected.append('smartlife')
            if getattr(self, 'solarman', None) and self.solarman.linked:
                expected.append('solarman')
            # On-demand network snapshots are not an overdue background source.
        result=self.telemetry.alerts(expected, self.collector.interval * 3 if self.collector else 900)
        for alert in result:
            if alert.get('source') == 'solarman':
                alert['device'] = SOLAR_DEVICE
        pump=self.pump_state();alarm_state=pump.get('pump_alarms',{})
        if pump.get('devices'):
            if alarm_state.get('status')!='ok':
                result.append({'id':'pump-alarms-unavailable','device':'heat-pump','source':'myuplink-alarms','active':True,'message':'Pump alarm status is unknown; collection did not confirm an empty alarm list.'})
            for item in alarm_state.get('items',[]):
                result.append({'id':item.get('id'),'device':'heat-pump','source':'pump-alarm','active':True,
                    'alarm_number':item.get('alarmNumber'),'severity':item.get('severity'),
                    'opened_at':item.get('createdDatetime'),'message':item.get('header'),
                    'description':item.get('description'),'checked_at':alarm_state.get('checked_at'),
                    'reset_available':alarm_state.get('reset_available',False),'reset_experimental':False})
        return result

    def start_collector(self, interval=300):
        from .collector import Collector
        if self.collector is None:
            self.collector = Collector(self, interval)
            self.collector.start()
            from .alarm_monitor import AlarmMonitor
            self.alarm_monitor = AlarmMonitor(self)
            self.alarm_monitor.start()

    def close(self):
        self.closing.set()
        self.myuplink.cancel_event.set()
        self.smartlife.cancel_event.set()
        solar = getattr(self, 'solarman', None)
        if solar:
            solar.close()
        if self.collector:
            self.collector.stop()
        if getattr(self, 'alarm_monitor', None):
            self.alarm_monitor.stop()
        # Keep the process lock held if an already-dispatched command is still
        # finishing. Process exit releases it; a second worker must not race it.
        live = self.action_lock.locked()
        if solar:
            live = live or solar.lock.locked()
        if getattr(self, 'alarm_monitor', None):
            live = live or self.alarm_monitor.thread.is_alive()
        for manager in (self.myuplink, self.smartlife):
            worker = getattr(manager, 'worker', None)
            if isinstance(worker, threading.Thread):
                worker.join(timeout=2)
                live = live or worker.is_alive()
            live = live or manager.state().get('busy') is True
        if getattr(self, 'directory_lock', None):
            if live:
                from .operations import retain_ownership
                retain_ownership(self.directory_lock)
            else:
                self.directory_lock.close()

    def _wait(self, manager, limit=120):
        deadline = time.monotonic() + limit
        while manager.state().get('busy'):
            if time.monotonic() >= deadline:
                cancel = getattr(manager, 'cancel_operation', None)
                if callable(cancel):
                    cancel()
                return False
            time.sleep(.1)
        return True

    def execute_action(self, action, device, payload):
        if getattr(self, 'closing', None) is not None and self.closing.is_set():
            raise RuntimeActionError('The service is shutting down. No new operation was started.', 503)
        if not isinstance(payload, dict):
            raise RuntimeActionError('Expected an action object.', 400)
        acquired=self.action_lock.acquire(timeout=30) if action=='network.refresh' else self.action_lock.acquire(blocking=False)
        if not acquired:
            raise RuntimeActionError('Another operation is in progress. Wait for it to finish.')
        try:
            if action in {'myuplink.change','myuplink.alarm_reset', 'smartlife.control', 'internet.block', 'internet.unblock','internet.set'} and not self.allow_controls:
                raise RuntimeActionError('Device controls are disabled by deployment configuration.', 403)
            if action=='myuplink.alarms_refresh':
                if device!='heat-pump' or payload:raise RuntimeActionError('Choose the pump alarm check.',400)
                observation=self.myuplink.check_alarms()
                if observation is None:raise RuntimeActionError('A pump operation is running. Wait for it to finish before checking alarms.')
                if not getattr(self,'alarm_monitor',None):raise RuntimeActionError('Alarm monitoring is unavailable; the check could not be saved.')
                self.alarm_monitor.store.observe(observation)
                good=(observation.get('status')=='ok' and observation.get('alarms_status')=='ok' and observation.get('connection_state')=='Connected')
                return {'status':'completed' if good else 'failed','message':'Pump alarm status refreshed.' if good else 'Pump alarm status could not be confirmed. Previously reported alarms have been retained.'}
            if action in {'myuplink.refresh', 'myuplink.credentials', 'myuplink.change'}:
                if self.myuplink.state()['busy']:
                    raise RuntimeActionError('A pump operation is already running.')
                change = None
                credentials = None
                if action == 'myuplink.change':
                    if device not in {'pump-circuit-1', 'pump-circuit-2'} or set(payload) != {'field', 'value', 'expected'}:
                        raise RuntimeActionError('Choose a circuit slope or offset.', 400)
                    change = {'circuit': int(device[-1]), **payload}
                else:
                    if device != 'heat-pump':
                        raise RuntimeActionError('Unknown pump.', 400)
                    credentials = payload if action == 'myuplink.credentials' else None
                    if action == 'myuplink.refresh' and payload:
                        raise RuntimeActionError('Refresh accepts no settings.', 400)
                try:
                    self.myuplink.start(credentials, change=change)
                except MyUplinkError as error:
                    return {'status':'failed','delivery':'not_sent','message':str(error)}
                if not self._wait(self.myuplink):
                    return {'status': 'uncertain', 'message': 'Operation exceeded its wait limit; do not resend a change.'}
                state = self.myuplink.state()
                if state['status'] == 'error':
                    # Transport failure may occur after a write. Do not report safe retry.
                    return state.get('change_outcome') or {'status': 'uncertain' if change else 'failed', 'message': state['message']}
                self.telemetry.capture(self.myuplink.state(), self.smartlife.state())
                if change:
                    if state.get('change_outcome'):
                        return state['change_outcome']
                    parameter = CURVES[change['circuit']][change['field']]
                    actual = next((p.get('value') for d in state['devices'] if d.get('name') == 'SHK200S'
                                   for p in d['points'] if p['parameterId'] == parameter), None)
                    return {'status': 'verified' if actual == change['value'] else 'uncertain',
                            'readback': actual, 'message': state.get('message')}
                return {'status': 'completed', 'message': state.get('message')}
            if action in {'smartlife.refresh', 'smartlife.control'}:
                if action == 'smartlife.refresh' and (device != 'smartlife' and not re.fullmatch(r'tuya-[0-9a-f]{16}',device) or payload):
                    raise RuntimeActionError('Invalid Smart Life refresh.', 400)
                if action == 'smartlife.control' and not re.fullmatch(r'tuya-[0-9a-f]{16}', device):
                    raise RuntimeActionError('Unknown thermostat.', 400)
                if action == 'smartlife.control' and 'expected' not in payload:
                    raise RuntimeActionError('Expected target required.', 400)
                if action == 'smartlife.control' and 'expected' in payload:
                    if payload.get('code') != 'temp_set' or type(payload['expected']) not in (int, float):
                        raise RuntimeActionError('Expected-value checks require a numeric thermostat target.', 400)
                    # The connector checks this against a fresh read of ONLY
                    # the affected thermostat immediately before dispatch.
                if action=='smartlife.refresh' and device!='smartlife':
                    self.smartlife.start(read_device=device)
                else:
                    self.smartlife.start(device if action == 'smartlife.control' else None,
                                         payload if action == 'smartlife.control' else None)
                if not self._wait(self.smartlife):
                    return {'status': 'uncertain', 'message': 'Smart Life operation has not finished; no retry was made.'}
                state = self.smartlife.state()
                self.telemetry.capture(self.myuplink.state(), state)
                if isinstance(state.get('outcome'),dict) and state['outcome']:
                    return state['outcome']
                return {'status': ('uncertain' if action == 'smartlife.control' else 'failed') if state.get('error') else
                                  'verified' if state.get('message') == 'Setting confirmed' else
                                  'uncertain' if action == 'smartlife.control' else 'completed',
                        'message': state.get('error') or state.get('message') or 'Read completed.'}
            if action == 'dashboard.refresh':
                if device != 'dashboard' or payload:
                    raise RuntimeActionError('Invalid dashboard refresh.', 400)
                completed, failed = [], []
                for name, manager, ready in [('myuplink', self.myuplink, self.myuplink.state().get('saved')),
                                              ('smartlife', self.smartlife, self.smartlife.state().get('linked'))]:
                    if not ready:
                        continue
                    try:
                        if not manager.state().get('busy'):
                            manager.start()
                        if not self._wait(manager):
                            failed.append(name)
                            continue
                        state = manager.state()
                        if state.get('error') or state.get('status') == 'error':
                            failed.append(name)
                        else:
                            completed.append(name)
                    except Exception:
                        failed.append(name)
                self.telemetry.capture(self.myuplink.state(), self.smartlife.state())
                return {'status': 'failed' if failed else 'completed', 'completed': completed, 'failed': failed,
                        'message': 'Some sources could not be refreshed.' if failed else 'Refresh completed.'}
            raise RuntimeActionError('This operation is unavailable.', 404)
        except RuntimeActionError:
            raise
        except (SmartLifeError, MyUplinkError, ValueError):
            raise RuntimeActionError('Action validation or device access failed. Inspect current state before retrying.') from None
        finally:
            self.action_lock.release()
