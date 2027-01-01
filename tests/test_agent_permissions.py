"""Capability and policy checks run entirely against fixture devices."""
import copy
import unittest

from network_dashboard.capabilities import catalog, compile_permissions, can_read, visible_catalog, check_current_control, project_state
from network_dashboard.policy import AgentPolicy, PolicyError


def fixture_state():
    return {'deployment':{'controls_enabled':True},'graph':{'nodes':[
        {'id':'internet'}, {'id':'router','name':'Main router','kind':'router'},
        {'id':'tuya-room','name':'Room','kind':'thermostat','smartlife':True,
         'controls':{'temp_set':{'type':'number','min':5,'max':35,'step':.5}}},
        {'id':'tuya-power','name':'PC power','kind':'switch','smartlife':True,
         'controls':{'switch':{'type':'boolean'}}},
        {'id':'pump-circuit-2','name':'Floors','kind':'heatingcurve','heatpump_child':True,
         'settings':{'offset':{'writable':True,'minValue':-10,'maxValue':10,'stepValue':1},
                     'slope':{'writable':True,'minValue':0,'maxValue':15,'stepValue':1}}}
    ]}}


def fixture_permissions():
    return {'schema_version':1,'id':'fixture-agent','requests_per_minute':120,
            'read_scopes':{'tuya-room':['state'],'pump-circuit-2':['history']},
            'controls':[{'device':'tuya-room','capability':'target_temperature',
                         'limits':{'min':18,'max':23,'max_delta':.5,'cooldown_seconds':900,'daily_limit':4}}]}


class CapabilitiesTests(unittest.TestCase):
    def test_approval_mode_survives_compilation_and_discovery(self):
        payload=fixture_permissions();payload['controls'][0]['approval_required']=True
        principal=compile_permissions(payload,fixture_state())
        self.assertTrue(principal['rules'][0]['approval_required'])
        cap=next(d for d in visible_catalog(principal,fixture_state())['devices'] if d['id']=='tuya-room')['controls'][0]
        self.assertTrue(cap['approval_required'])
        payload['controls'][0]['approval_required']='false'
        with self.assertRaises(ValueError):compile_permissions(payload,fixture_state())

    def test_missing_live_value_does_not_invalidate_a_previously_selected_read(self):
        state=fixture_state();room=state['graph']['nodes'][2];room.update(temperature=20,target=21,battery=80,mode='auto')
        v=fixture_permissions();v.update(schema_version=2,controls=[],state_fields={'tuya-room':['temperature','target','battery','mode']})
        compile_permissions(v,state)
        room.update(temperature=None,target=None,battery=None,mode=None)
        principal=compile_permissions(v,state)
        device=next(d for d in catalog(state)['devices'] if d['id']=='tuya-room')
        self.assertTrue(all(r['reported'] is False for r in device['readings'] if r['id'] in v['state_fields']['tuya-room']))
        self.assertIn('battery',project_state(principal,room,device))
        self.assertIsNone(project_state(principal,room,device)['battery'])

    def test_catalog_excludes_power_controls_and_disabled_deployment_controls(self):
        state=fixture_state();devices={d['id']:d for d in catalog(state)['devices']}
        self.assertNotIn('internet',devices)
        self.assertEqual(devices['tuya-power']['controls'],[])
        self.assertEqual([c['id'] for c in devices['pump-circuit-2']['controls']],['curve_offset','curve_slope'])
        state['deployment']['controls_enabled']=False
        self.assertFalse(any(d['controls'] for d in catalog(state)['devices']))

    def test_compile_requires_known_devices_scopes_and_complete_numeric_bounds(self):
        variants=[]
        def mutate(fn):
            v=fixture_permissions();fn(v);variants.append(v)
        mutate(lambda v:v['read_scopes'].update(unknown=['state']))
        mutate(lambda v:v['read_scopes'].update({'tuya-room':['alerts']}))
        mutate(lambda v:v['read_scopes'].update({'tuya-room':['state','secret']}))
        mutate(lambda v:v.update(requests_per_minute=True))
        mutate(lambda v:v.update(schema_version=True))
        mutate(lambda v:v['controls'][0].update(capability='switch'))
        mutate(lambda v:v['controls'].append(copy.deepcopy(v['controls'][0])))
        for key,value in [('min',-1),('max',40),('max_delta',0),('min',float('nan')),
                          ('cooldown_seconds',1.5),('cooldown_seconds',-2),('daily_limit',0),('daily_limit',True)]:
            mutate(lambda v,k=key,x=value:v['controls'][0]['limits'].update({k:x}))
        for v in variants:
            with self.subTest(payload=v),self.assertRaises(ValueError):compile_permissions(v,fixture_state())

    def test_read_scope_and_device_specific_capabilities_are_projected(self):
        p=compile_permissions(fixture_permissions(),fixture_state())
        self.assertTrue(can_read(p,'tuya-room','state'))
        self.assertFalse(can_read(p,'tuya-room','history'))
        self.assertTrue(can_read(p,'pump-circuit-2','history'))
        devices={d['id']:d for d in visible_catalog(p,fixture_state())['devices']}
        self.assertEqual(set(devices),{'tuya-room','pump-circuit-2'})
        self.assertEqual(devices['pump-circuit-2']['controls'],[])
        cap=devices['tuya-room']['controls'][0]
        self.assertEqual((cap['min'],cap['max'],cap['limits']['daily_limit']),(18,23,4))
        self.assertNotIn('defaults',cap)

    def test_policy_enforces_exact_device_field_delta_and_payload(self):
        p=compile_permissions(fixture_permissions(),fixture_state());policy=AgentPolicy()
        value={'code':'temp_set','value':21,'expected':20.5}
        self.assertEqual(policy.authorize(p,'smartlife.control','tuya-room',value)['daily_limit'],4)
        for action,device,payload in [('smartlife.control','tuya-power',value),
            ('myuplink.change','pump-circuit-2',{'field':'offset','value':1,'expected':0}),
            ('smartlife.control','tuya-room',{**value,'value':24}),
            ('smartlife.control','tuya-room',{**value,'expected':20}),
            ('smartlife.control','tuya-room',{**value,'code':'switch'}),
            ('smartlife.control','tuya-room',{**value,'extra':True})]:
            with self.subTest(action=action,device=device,payload=payload),self.assertRaises(PolicyError):policy.authorize(p,action,device,payload)

    def test_current_control_rechecks_step_support_and_deployment(self):
        state=fixture_state();p={'code':'temp_set','value':21,'expected':20.5}
        check_current_control(state,'tuya-room','smartlife.control',p)
        for value in [21.1,36,True,float('inf')]:
            with self.subTest(value=value),self.assertRaises(ValueError):check_current_control(state,'tuya-room','smartlife.control',{**p,'value':value})
        state['deployment']['controls_enabled']=False
        with self.assertRaises(ValueError):check_current_control(state,'tuya-room','smartlife.control',p)

    def test_parameter_reads_hide_other_values_and_nested_curve_parameters(self):
        state=fixture_state();room=state['graph']['nodes'][2];room.update(temperature=20,target=21,battery=80,mode='auto')
        v=fixture_permissions();v.update(schema_version=2,state_fields={'tuya-room':['temperature']},controls=[])
        p=compile_permissions(v,state);schema={d['id']:d for d in catalog(state)['devices']}
        exposed=project_state(p,room,schema['tuya-room'])
        self.assertEqual(exposed['temperature'],20)
        for key in ('target','battery','mode','status'):self.assertNotIn(key,exposed)
        self.assertEqual([r['id'] for r in visible_catalog(p,state)['devices'][0]['readings']],['temperature'])
        v['read_scopes']={'pump-circuit-2':['state']};v['state_fields']={'pump-circuit-2':['settings.offset']}
        p=compile_permissions(v,state);curve=state['graph']['nodes'][-1]
        self.assertEqual(set(project_state(p,curve,schema[curve['id']])['settings']),{'offset'})

    def test_parameter_permissions_validate_required_read_and_unknown_parameters(self):
        state=fixture_state();v=fixture_permissions();v.update(schema_version=2,state_fields={'tuya-room':['status']})
        with self.assertRaises(ValueError):compile_permissions(v,state)
        v['state_fields']['tuya-room']=['target'];compile_permissions(v,state)
        for fields in ({},{'tuya-room':['secret']},{'tuya-room':['target','target']},{'router':['status']}):
            with self.subTest(fields=fields),self.assertRaises(ValueError):compile_permissions({**v,'state_fields':fields},state)

    def test_no_network_controls_are_offered(self):
        state=fixture_state();state['deployment']['local_devices_enabled']=True
        for suffix,extra in [('112233445566',{}),('112233445577',{'managed':True}),('112233445588',{'is_this_pc':True})]:
            state['graph']['nodes'].append({'id':'client-'+suffix,'mac':'10:22:33:44:55:66',**extra})
        devices={d['id']:d for d in catalog(state)['devices']}
        self.assertFalse(any(c['id']=='internet_access' for c in devices['client-112233445566']['controls']))
        self.assertEqual(devices['client-112233445577']['controls'],[])
        self.assertEqual(devices['client-112233445588']['controls'],[])
