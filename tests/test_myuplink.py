"""No vendor traffic; verify scopes, redaction and local request protections."""
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from network_dashboard.myuplink import MyUplink, MyUplinkError, BASE




class MyUplinkTests(unittest.TestCase):
    def test_owner_circuit_mapping_and_reported_graph(self):
        pump = MyUplink(Path('unused'))
        pump.result = {'checked_at': 'now', 'devices': [{'name': 'SHK200S', 'connection_state': 'Connected',
                       'points': [{'parameterId': key, 'value': value} for key, value in
                                  [('47007', 6), ('47011', 2), ('47006', 4), ('47010', 1),
                                   ('43009', 35), ('43008', 28), ('40004', 8)]]}]}
        pump.history = [{'circuit': 1, 'outside': 8, 'target': 35, 'slope': 6, 'offset': 2},
                        {'circuit': 1, 'outside': 8, 'target': 30, 'slope': 5, 'offset': 2}]
        cards = pump.cards()
        self.assertEqual([c['name'] for c in cards], ['Radiators', 'Floors', 'Outdoor', 'Electrical load'])
        self.assertEqual(cards[0]['settings']['slope']['value'], 6)
        self.assertEqual(cards[1]['settings']['offset']['value'], 1)
        self.assertEqual(len(cards[0]['samples']), 1)
        self.assertEqual(cards[2]['temperature'], 8)

    def test_phase_roles_use_reported_configuration_and_preserve_units(self):
        pump=MyUplink(Path('unused'))
        pump.result={'devices':[{'name':'SHK200S','points':[
            {'parameterId':'48657','strVal':'L1','value':1},
            {'parameterId':'40083','value':3,'parameterUnit':'A','timestamp':'phase1-time'},
            {'parameterId':'40081','value':.1,'parameterUnit':'A'},
            {'parameterId':'40079','value':.2,'parameterUnit':'A'},
            {'parameterId':'32486','value':.73,'parameterUnit':'kW'},
            {'parameterId':'40071','value':33.2},{'parameterId':'40152','value':30.8},
            {'parameterId':'40007','value':27.7},{'parameterId':'40129','value':27.1}]}]}
        cards=pump.cards();electric=cards[-1]
        self.assertEqual(electric['compressor_phase'],'L1')
        self.assertEqual([p['role'] for p in electric['phases']],['compressor','heater','heater'])
        self.assertEqual([p['reading']['value'] for p in electric['phases']],[3,.1,.2])
        self.assertEqual(electric['phases'][0]['reading']['parameterUnit'],'A')
        self.assertEqual(electric['total_power']['value'],.73)
        self.assertEqual(cards[0]['supply']['value'],33.2)
        self.assertEqual(cards[1]['return']['value'],27.1)
        self.assertIn('unverified',cards[0]['sensor_assignment'])
        pump.result['devices'][0]['points'].append({'parameterId':'48656','strVal':'L2','value':2})
        self.assertIsNone(pump.cards()[-1]['compressor_phase'])
        self.assertTrue(all(p['role']=='unknown' for p in pump.cards()[-1]['phases']))

    def test_setting_change_audits_original_and_checks_readback(self):
        pump = MyUplink(Path('unused')); pump._save = Mock(); pump._authorize = Mock()
        def inventory(value):
            return {'devices': [{'id': 'pump', 'name': 'SHK200S', 'connection_state': 'Connected', 'points': [
                {'parameterId': '47011', 'writable': True, 'value': value,
                 'minValue': -10, 'maxValue': 10, 'stepValue': 1}]}]}
        pump._read = Mock(return_value=inventory(2))
        pump.cancel_event.wait = Mock(return_value=False)
        pump._json = Mock(side_effect=[{'47011': 'modified'},
                                      inventory(2)['devices'][0]['points'], inventory(3)['devices'][0]['points']])
        result = pump._change(Mock(), {}, {'circuit':1, 'field':'offset', 'expected':2, 'value':3})
        self.assertEqual(result['change_outcome']['status'], 'verified')
        self.assertEqual([call.args[1] for call in pump._json.call_args_list], ['PATCH','GET','GET'])
        self.assertEqual(pump._json.call_args_list[0].kwargs['json'], {'47011':'3'})
        self.assertEqual(pump._save.call_args.args[1]['before'], 2)
        self.assertEqual(pump._save.call_args.args[1]['status'], 'verified')

    def test_conflicting_value_prevents_write(self):
        pump = MyUplink(Path('unused'));pump._authorize=Mock();pump._json=Mock()
        pump._read=Mock(return_value={'devices':[{'name':'SHK200S','id':'pump','connection_state':'Connected','points':[
            {'parameterId':'47007','writable':True,'value':7}]}]})
        with self.assertRaises(MyUplinkError):
            pump._change(Mock(),{}, {'circuit':1,'field':'slope','expected':5,'value':6})
        pump._json.assert_not_called()

    def test_write_transport_error_is_not_retried(self):
        pump=MyUplink(Path('unused'));pump._authorize=Mock();pump._save=Mock()
        pump._read=Mock(return_value={'devices':[{'name':'SHK200S','id':'pump','connection_state':'Connected','points':[
            {'parameterId':'47006','writable':True,'value':5}]}]})
        pump.cancel_event.wait = Mock(return_value=False)
        pump._json=Mock(side_effect=[OSError('private transport detail'), [{'parameterId':'47006','value':6}]])
        result=pump._change(Mock(),{}, {'circuit':2,'field':'slope','expected':5,'value':6})
        self.assertEqual([call.args[1] for call in pump._json.call_args_list], ['PATCH','GET'])
        self.assertEqual(result['change_outcome']['status'], 'verified')
        self.assertNotIn('private',result['message'])

    def test_read_scope_finite_reads_and_projection(self):
        session = Mock()
        values = [
            {'access_token': 'TOKEN-FIXTURE', 'scope': 'READSYSTEM'},
            {'systems': [{'name': 'Home', 'devices': [{'id': 'abc/123', 'currentFwVersion': '9727R5', 'product': {'name': 'Pump'}}]}]},
            [{'parameterId': '1', 'parameterName': 'Outside', 'value': -2, 'parameterUnit': 'Â°C', 'secret': 'HIDDEN'}]]
        responses = []
        for value in values:
            r = Mock(status_code=200, content=b'{}'); r.json.return_value = value
            responses.append(r)
        session.request.side_effect = responses
        result = MyUplink(Path('unused'))._read(session, {'client_id': 'CLIENT', 'client_secret': 'SECRET'})
        calls = session.request.call_args_list
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0].kwargs['data']['scope'], 'READSYSTEM')
        self.assertEqual(calls[0].kwargs['data']['grant_type'], 'client_credentials')
        self.assertEqual([c.args[0] for c in calls], ['POST', 'GET', 'GET'])
        self.assertEqual(calls[2].args[1], BASE + '/v2/devices/abc%2F123/points')
        self.assertTrue(all(c.kwargs['allow_redirects'] is False for c in calls))
        self.assertEqual(result['devices'][0]['firmware'], '9727R5')
        for secret in ['TOKEN-FIXTURE', 'CLIENT', 'SECRET', 'HIDDEN']:
            self.assertNotIn(secret, json.dumps(result))

    def test_unexpected_write_scope_stops_before_device_read(self):
        session = Mock(); r = Mock(status_code=200, content=b'{}')
        r.json.return_value = {'access_token': 'TOKEN', 'scope': 'READSYSTEM WRITESYSTEM'}
        session.request.return_value = r
        with self.assertRaises(MyUplinkError):
            MyUplink(Path('unused'))._read(session, {})
        self.assertEqual(session.request.call_count, 1)

    def test_actual_alarms_are_scoped_to_the_pump_and_unknown_is_explicit(self):
        pump=MyUplink(Path('unused'))
        def read(session,method,path,**kwargs):
            self.assertEqual(method,'GET')
            if path=='/v2/systems/me':return {'systems':[{'systemId':'system-fixture','devices':[{'id':'pump','name':'SHK200S'}]}]}
            if path.endswith('/points'):return []
            return {'notifications':[{'id':'alarm-fixture','deviceId':'pump','alarmNumber':42,'header':'Check unit','status':'Active'},
                                     {'id':'foreign-alarm','deviceId':'other-pump','header':'Private foreign alarm'}]}
        pump._json=Mock(side_effect=read)
        result=pump._read(Mock(),{},authorized=True)['pump_alarms']
        self.assertEqual(result['status'],'ok');self.assertEqual(len(result['items']),1)
        self.assertEqual(result['items'][0]['alarmNumber'],42)
        self.assertNotIn('foreign',json.dumps(result));self.assertFalse(result['reset_available'])
        def failure(session,method,path,**kwargs):
            if '/notifications/active' in path:raise MyUplinkError('Alarm read failed')
            return read(session,method,path,**kwargs)
        pump._json=Mock(side_effect=failure)
        result=pump._read(Mock(),{},authorized=True)['pump_alarms']
        self.assertEqual(result['status'],'unknown');self.assertEqual(result['items'],[])

    def test_vendor_errors_do_not_echo_body(self):
        session = Mock(); session.request.return_value = Mock(status_code=401, content=b'private-secret')
        with self.assertRaises(MyUplinkError) as error:
            MyUplink._json(session, 'POST', '/oauth/token')
        self.assertNotIn('private-secret', str(error.exception))
