"""Token quotas never charge owner actions or another token's usage."""
from pathlib import Path
import tempfile
import unittest
from network_dashboard.repository import Repository, CommandConflict
from network_dashboard.approvals import Approvals


class TokenQuotaTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.repo=Repository(Path(self.temp.name)/'operations.sqlite3')
        self.approvals=Approvals(self.repo)
        self.number=0

    def action(self,actor,rule=None,status='verified'):
        self.number+=1
        record,new=self.repo.reserve(actor,'smartlife.control','room',f'fixture-key-{self.number}',
                                     f'fingerprint-{self.number}','Fixture',rule)
        self.assertTrue(new);self.repo.update(record['id'],status)
        return record

    def proposal(self,actor):
        self.number+=1
        return self.approvals.create(actor,'smartlife.control','room',f'proposal-key-{self.number}',
                                     f'fingerprint-{self.number}','Fixture',{'code':'temp_set','value':24,'expected':23})

    def test_owner_and_other_token_do_not_use_token_daily_allowance(self):
        for actor in ['owner','owner','owner','agent:other','agent:other']:self.action(actor)
        rule={'daily_limit':1,'cooldown_seconds':0}
        self.action('agent:first',rule)
        with self.assertRaisesRegex(CommandConflict,'daily limit'):self.action('agent:first',rule)
        self.action('owner')  # Token exhaustion does not restrict the owner.
        self.action('agent:fresh-token',rule)

    def test_cooldown_only_looks_at_requesting_token_and_survives_reopen(self):
        rule={'daily_limit':20,'cooldown_seconds':3600}
        self.action('owner');self.action('agent:other',rule)
        self.action('agent:first',rule)
        self.repo=Repository(self.repo.path)
        with self.assertRaisesRegex(CommandConflict,'cooldown'):self.action('agent:first',rule)
        self.action('owner')
        self.action('agent:third',rule)

    def test_approval_uses_proposing_token_and_cannot_bypass_its_limit(self):
        self.action('owner');self.action('agent:other')
        rule={'daily_limit':1,'cooldown_seconds':3600}
        first=self.proposal('agent:first')
        self.assertTrue(self.approvals.decide(first,True,rule))
        self.repo.update(first,'verified')
        self.action('owner')
        second=self.proposal('agent:first')
        with self.assertRaises(CommandConflict):self.approvals.decide(second,True,rule)
        independent=self.proposal('agent:independent')
        self.assertTrue(self.approvals.decide(independent,True,rule))
        self.repo.update(independent,'verified')

    def test_active_action_still_blocks_other_actors(self):
        record,_=self.repo.reserve('owner','smartlife.control','room','active-key','hash','Fixture')
        with self.assertRaisesRegex(CommandConflict,'Another action'):
            self.action('agent:first',{'daily_limit':12,'cooldown_seconds':900})
        self.repo.update(record['id'],'verified')
        self.action('agent:first',{'daily_limit':12,'cooldown_seconds':900})

    def test_uncertain_attempt_still_counts_only_for_its_own_token(self):
        self.action('agent:first',status='uncertain')
        rule={'daily_limit':1,'cooldown_seconds':0}
        with self.assertRaisesRegex(CommandConflict,'daily limit'):self.action('agent:first',rule)
        self.action('agent:other',rule)


if __name__=='__main__':unittest.main()
