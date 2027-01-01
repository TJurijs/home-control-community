import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from network_dashboard.repository import Repository,CommandConflict
from network_dashboard.approvals import Approvals
from network_dashboard.security import MachineLimiter


class LimitErrorTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.repo=Repository(Path(self.tmp.name)/'operations.sqlite3')

    def attempt(self,when,key,actor='agent:one'):
        with patch('network_dashboard.repository.time.time',return_value=when):
            r,_=self.repo.reserve(actor,'smartlife.control','room',key,key,'Fixture')
            self.repo.update(r['id'],'verified')

    def test_daily_limit_reports_exact_count_and_time_to_free_enough_slots(self):
        for when,key in [(100,'a'),(200,'b'),(300,'c')]:self.attempt(when,key)
        self.attempt(399,'owner','owner')
        with patch('network_dashboard.repository.time.time',return_value=400):
            with self.assertRaises(CommandConflict) as caught:
                self.repo.reserve('agent:one','smartlife.control','room','new-key','hash','Fixture',{'daily_limit':2,'cooldown_seconds':300})
        e=caught.exception
        self.assertEqual(e.code,'daily_limit_reached');self.assertEqual(e.details['used'],3)
        self.assertEqual(e.details['retry_after_seconds'],200+86400-400)
        self.assertTrue(e.details['cooldown_active']);self.assertIn('3 of 2',str(e))
        self.assertEqual(e.detail()['code'],'daily_limit_reached')

    def test_cooldown_is_distinct_and_reports_only_remaining_seconds(self):
        self.attempt(100,'first')
        with patch('network_dashboard.repository.time.time',return_value=200):
            with self.assertRaises(CommandConflict) as caught:
                self.repo.reserve('agent:one','smartlife.control','room','new-key','hash','Fixture',{'daily_limit':12,'cooldown_seconds':900})
        e=caught.exception;self.assertEqual(e.code,'cooldown_active')
        self.assertEqual(e.details['retry_after_seconds'],800)
        self.assertFalse(e.details['daily_limit_active'])

    def test_busy_and_idempotency_conflict_have_separate_codes(self):
        r,_=self.repo.reserve('agent:one','smartlife.control','room','same-key','hash','Fixture')
        with self.assertRaises(CommandConflict) as caught:self.repo.reserve('agent:one','smartlife.control','room','same-key','different','Fixture')
        self.assertEqual(caught.exception.code,'idempotency_conflict')
        with self.assertRaises(CommandConflict) as caught:self.repo.reserve('agent:two','smartlife.control','room','new-key','hash','Fixture')
        self.assertEqual(caught.exception.code,'action_busy');self.assertEqual(caught.exception.details,{})

    def test_rate_window_returns_current_usage_and_remaining_wait(self):
        clock=lambda:10
        limiter=MachineLimiter(clock);self.assertTrue(limiter.allow('one',1));self.assertFalse(limiter.allow('one',1))
        limiter.clock=lambda:25
        self.assertEqual(limiter.rejection('one',1),{'used':1,'limit':1,'window_seconds':60,'retry_after_seconds':45})

    def test_approval_uses_same_limit_details_and_keeps_request_pending(self):
        self.attempt(100,'first')
        approvals=Approvals(self.repo)
        with patch('network_dashboard.approvals.time.time',return_value=200):
            ident=approvals.create('agent:one','smartlife.control','room','proposal','hash','Fixture',{})
            with self.assertRaises(CommandConflict) as caught:
                approvals.decide(ident,True,{'daily_limit':1,'cooldown_seconds':900})
            self.assertEqual(approvals.record(ident)['status'],'awaiting_approval')
        self.assertEqual(caught.exception.code,'daily_limit_reached')
        self.assertEqual(caught.exception.details['used'],1)
        self.assertEqual(caught.exception.details['retry_after_seconds'],86300)
