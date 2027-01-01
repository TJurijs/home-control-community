"""Automatic allowances escalate to exact owner approvals; fixture devices only."""
import copy,time,unittest
from unittest.mock import patch
import test_production_api as fixtures
from test_agent_permissions import fixture_state,fixture_permissions
from network_dashboard.capabilities import compile_permissions,visible_catalog
from network_dashboard.repository import CommandConflict


class AutomaticApprovalTests(unittest.TestCase):
    setUp=fixtures.ProductionTests.setUp
    tearDown=fixtures.ProductionTests.tearDown
    login=fixtures.ProductionTests.login
    save_policy=fixtures.ProductionTests.save_policy
    agent_headers=fixtures.ProductionTests.agent_headers

    def configure(self,**limits):
        self.runtime.state.return_value=fixture_state()
        self.runtime.state.return_value['graph']['nodes'][2].update(target=20,temperature=20)
        self.rule={'device':'tuya-room','action':'smartlife.control','field':'temp_set','min':15,'max':27,
                   'max_delta':-1,'cooldown_seconds':-1,'daily_limit':24,'approval_required':False,'approval_on_exceed':True,**limits}
        self.rows[0].update(devices=['tuya-room'],rules=[self.rule]);self.save_policy()
        self.serial=0

    def submit(self,value=24,expected=20,key=None):
        self.serial+=1
        return self.client.post('/api/v1/commands',headers={**self.agent_headers(),'Idempotency-Key':key or f'auto-fixture-{self.serial}'},
            json={'action':'smartlife.control','device':'tuya-room','payload':{'code':'temp_set','value':value,'expected':expected},'reason':'Fixture comfort adjustment'})

    def done(self,reply):
        self.assertEqual(reply.status_code,202,reply.text);ident=reply.json()['id']
        for _ in range(100):
            result=self.app.state.repository.command(ident)
            if result['status'] not in ('queued','running'):return result
            time.sleep(.01)
        self.fail('Fixture command did not finish')

    def approve(self,ident):
        return self.client.post('/api/approvals/'+ident,headers=self.login(),json={'approve':True})

    def seed(self,when=None,field='temp_set',action='smartlife.control',device='tuya-room'):
        self.serial+=1;rule={**self.rule,'field':field}
        with patch('network_dashboard.repository.time.time',return_value=when or time.time()):
            record,_=self.app.state.repository.reserve('agent:hermes',action,device,f'seed-fixture-{self.serial}','hash','Fixture',rule)
            self.app.state.repository.update(record['id'],'verified')

    def test_full_automatic_range_accepts_large_changes_and_never_needs_approval(self):
        self.configure()
        result=self.done(self.submit(27,15))
        self.assertEqual(result['status'],'verified');self.assertNotIn('approval',result)
        self.runtime.execute_action.assert_called_once()

    def test_outside_range_is_one_exact_proposal_then_approved_once(self):
        self.configure()
        reply=self.submit(28,key='same-intent-fixture');self.assertEqual(reply.status_code,202,reply.text)
        item=reply.json();self.assertEqual(item['status'],'awaiting_approval')
        self.assertEqual(item['approval']['reasons'][0]['code'],'value_out_of_range')
        self.assertEqual(item['approval']['payload']['value'],28)
        self.assertEqual(self.submit(28,key='same-intent-fixture').json()['id'],item['id'])
        self.runtime.execute_action.assert_not_called()
        approved=self.approve(item['id']);self.assertEqual(approved.status_code,200,approved.text)
        self.assertEqual(self.done(reply)['status'],'verified')
        self.approve(item['id']);self.runtime.execute_action.assert_called_once()

    def test_device_range_and_step_cannot_be_overridden(self):
        self.configure()
        for value in [36,21.1]:self.assertEqual(self.submit(value).status_code,403)
        self.assertEqual(self.app.state.repository.recent(),[])
        self.runtime.execute_action.assert_not_called()

    def test_25th_automatic_attempt_requests_approval_and_approval_does_not_reset_usage(self):
        self.configure()
        for _ in range(24):self.seed()
        reply=self.submit();self.assertEqual(reply.json()['status'],'awaiting_approval')
        details=reply.json()['approval']['reasons'][0]
        self.assertEqual(details['code'],'daily_limit_reached');self.assertEqual(details['details']['used'],24)
        self.assertEqual(self.approve(reply.json()['id']).status_code,200)
        self.assertEqual(self.done(reply)['status'],'verified')
        again=self.submit();self.assertEqual(again.json()['status'],'awaiting_approval')
        self.assertEqual(again.json()['approval']['reasons'][0]['details']['used'],24)

    def test_approved_change_does_not_extend_automatic_cooldown(self):
        self.configure(cooldown_seconds=900)
        self.seed(time.time()-1000)
        proposal=self.submit(28);self.assertEqual(self.approve(proposal.json()['id']).status_code,200)
        self.assertEqual(self.done(proposal)['status'],'verified')
        self.assertEqual(self.done(self.submit(26,28))['status'],'verified')
        self.assertEqual(self.runtime.execute_action.call_count,2)

    def test_step_and_cooldown_exceedance_both_offer_approval(self):
        self.configure(max_delta=1,cooldown_seconds=900)
        too_big=self.submit(24,20);self.assertEqual(too_big.json()['approval']['reasons'][0]['code'],'max_change_exceeded')
        self.seed()
        cooling=self.submit(21,20);self.assertEqual(cooling.json()['approval']['reasons'][0]['code'],'cooldown_active')
        self.runtime.execute_action.assert_not_called()

    def test_revoking_approval_mode_or_control_prevents_approval(self):
        self.configure();proposal=self.submit(28)
        self.rule['approval_on_exceed']=False;self.save_policy()
        self.assertEqual(self.approve(proposal.json()['id']).status_code,409)
        self.rows[0]['rules']=[];self.save_policy()
        self.assertEqual(self.approve(proposal.json()['id']).status_code,409)
        self.runtime.execute_action.assert_not_called()

    def test_expired_fallback_request_cannot_execute_and_forged_approval_is_rejected(self):
        self.configure();proposal=self.submit(28);ident=proposal.json()['id']
        with self.app.state.repository.connect() as db:db.execute('UPDATE approvals SET expires=0 WHERE command_id=?',(ident,))
        self.assertEqual(self.approve(ident).json()['status'],'expired')
        response=self.client.post('/api/v1/commands',headers={**self.agent_headers(),'Idempotency-Key':'forged-fixture-key'},
            json={'action':'smartlife.control','device':'tuya-room','payload':{'code':'temp_set','value':28,'expected':20,'approved':True},'reason':'Fixture'})
        self.assertEqual(response.status_code,403);self.runtime.execute_action.assert_not_called()

    def test_queued_automatic_command_rechecks_tightened_limits_before_dispatch(self):
        self.configure()
        with patch('network_dashboard.web.threading.Thread') as thread:
            reply=self.submit(24);job=thread.call_args.kwargs['target']
            self.rule['max']=23;self.save_policy();job()
        self.assertEqual(self.app.state.repository.command(reply.json()['id'])['status'],'failed')
        self.runtime.execute_action.assert_not_called()

    def test_new_automatic_allowances_are_per_control_not_shared_between_pump_settings(self):
        self.configure(daily_limit=1)
        self.seed(field='offset',action='myuplink.change',device='pump-circuit-2')
        self.seed(field='slope',action='myuplink.change',device='pump-circuit-2')
        with self.assertRaises(CommandConflict):self.seed(field='offset',action='myuplink.change',device='pump-circuit-2')


class AutomaticSchemaTests(unittest.TestCase):
    def test_disabled_step_cooldown_and_fallback_roundtrip_without_widening_device_capabilities(self):
        payload=fixture_permissions();control=payload['controls'][0]
        control.update(approval_on_exceed=True,approval_required=False)
        control['limits'].update(min=15,max=27,max_delta=-1,cooldown_seconds=-1,daily_limit=24)
        principal=compile_permissions(payload,fixture_state())
        cap=visible_catalog(principal,fixture_state())['devices'][0]['controls'][0]
        self.assertEqual((cap['min'],cap['max']),(5,35));self.assertTrue(cap['approval_on_exceed'])
        self.assertEqual(cap['limits'],control['limits'])
        for key in ['max_delta','cooldown_seconds']:
            invalid=copy.deepcopy(payload);invalid['controls'][0]['limits'][key]=-2
            with self.assertRaises(ValueError):compile_permissions(invalid,fixture_state())
