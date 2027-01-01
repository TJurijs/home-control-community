import copy
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock
import requests
from network_dashboard.smartlife import SmartLife, public_id
from test_smartlife import thermostat


def device(value=23):
    row=thermostat();row['status']['temp_set']=value
    d=NS(**{k:v for k,v in row.items() if k not in {'functions','status_range'}})
    d.function={k:NS(**v) for k,v in row['functions'].items()}
    d.status_range={k:NS(**v) for k,v in row['status_range'].items()}
    return d


class ReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.manager=Mock();self.manager.customer_api.post.return_value={'success':True}
        self.service=SmartLife(Path(self.tmp.name),manager_factory=lambda:self.manager,pause=lambda _:None)
        self.service.rows=[thermostat(),{'id':'unrelated','name':'Other','checked_at':'old','category':'wg2'}]
        self.service._save=Mock()
        self.identity=public_id('private-id')

    def run_change(self,reads,expected=23):
        self.manager.device_repository.query_devices_by_ids.side_effect=reads
        self.service._work(self.identity,{'code':'temp_set','value':24,'expected':expected})
        return self.service.outcome

    def test_late_confirmation_reads_only_one_device_and_sends_once(self):
        old=copy.deepcopy(self.service.rows[1])
        result=self.run_change([[device()],[device()],[device(24)]])
        self.assertEqual(result['status'],'verified')
        self.manager.customer_api.post.assert_called_once()
        self.manager.update_device_cache.assert_not_called()
        for call in self.manager.device_repository.query_devices_by_ids.call_args_list:
            self.assertEqual(call.args,(['private-id'],))
        self.assertEqual(self.service.rows[1],old)

    def test_read_timeout_retries_but_never_repeats_the_write(self):
        result=self.run_change([requests.ReadTimeout('SECRET URL'),[device()],[device(24)]])
        self.assertEqual(result['status'],'verified')
        self.manager.customer_api.post.assert_called_once()

    def test_failing_precheck_sends_nothing_and_diagnostics_are_sanitized(self):
        result=self.run_change([requests.ReadTimeout('SECRET'),requests.ReadTimeout('SECRET')])
        self.assertEqual(result['delivery'],'not_sent')
        self.assertEqual(result['diagnostic'],'read_timeout')
        self.assertNotIn('SECRET',str(result));self.manager.customer_api.post.assert_not_called()

    def test_write_timeout_has_unknown_delivery_and_is_not_retried(self):
        self.manager.customer_api.post.side_effect=requests.ReadTimeout('SECRET')
        result=self.run_change([[device()]])
        self.assertEqual(result['status'],'uncertain');self.assertEqual(result['delivery'],'unknown')
        self.manager.customer_api.post.assert_called_once()

    def test_failed_confirmation_retains_acceptance_and_last_actual_reading(self):
        result=self.run_change([[device()]]+[requests.ReadTimeout('SECRET')]*6)
        self.assertEqual(result['delivery'],'accepted');self.assertEqual(result['confirmation'],'pending')
        self.assertEqual(self.service.rows[0]['status']['temp_set'],23)
        self.manager.customer_api.post.assert_called_once()

    def test_changed_expected_target_blocks_dispatch(self):
        result=self.run_change([[device(22)]])
        self.assertEqual(result['delivery'],'not_sent');self.manager.customer_api.post.assert_not_called()

    def test_already_correct_target_avoids_unnecessary_write(self):
        result=self.run_change([[device(24)]],expected=24)
        self.assertEqual(result['confirmation'],'confirmed');self.manager.customer_api.post.assert_not_called()

    def test_targeted_manual_refresh_has_no_control_post_or_unrelated_refresh(self):
        self.manager.device_repository.query_devices_by_ids.return_value=[device(24)]
        self.service._work(None,None,self.identity)
        self.assertEqual(self.service.outcome['status'],'completed')
        self.manager.customer_api.post.assert_not_called()
        self.manager.update_device_cache.assert_not_called()
        self.assertEqual(self.service.rows[0]['status']['temp_set'],24)

    def test_explicit_vendor_rejection_is_distinct_from_unknown_delivery(self):
        error=Exception('SECRET');error.error_code='1004'
        self.manager.customer_api.post.side_effect=error
        result=self.run_change([[device()]])
        self.assertEqual(result['status'],'failed');self.assertEqual(result['delivery'],'rejected')
        self.assertEqual(result['diagnostic'],'vendor_1004');self.assertNotIn('SECRET',str(result))


if __name__=='__main__':unittest.main()
