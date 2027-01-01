"""Use isolated installations only. No account or device is required."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from network_dashboard.__main__ import configuration, initialize
from network_dashboard.demo import SampleHome
from network_dashboard.web import create_app

ORIGIN = 'http://testserver'
PASSWORD = 'local-test-account'
HEADERS = {'Origin':ORIGIN, 'X-Dashboard-Request':'1'}


class CommunityTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        initialize(self.root, PASSWORD)
        self.enterContext(patch.dict(os.environ, HOME_MASTER_KEY_FILE=str(self.root/'storage.key')))
        self.settings = configuration(self.root,ORIGIN)

    def signed_in(self, runtime=None):
        client = self.enterContext(TestClient(create_app(self.settings,runtime)))
        self.assertEqual(client.get('/api/state',headers=HEADERS).status_code,401)
        self.assertEqual(client.get('/readyz').status_code,200)
        reply = client.post('/api/auth/login',json={'password':PASSWORD},headers=HEADERS)
        self.assertEqual(reply.status_code,200)
        client.headers.update(HEADERS)
        state = client.get('/api/state').json()
        client.headers.update({'X-Dashboard-Token':state['request_token']})
        return client, state

    def test_empty_installation_starts_with_controls_off(self):
        client, state = self.signed_in()
        self.assertFalse(state['demo'])
        self.assertFalse(state['deployment']['controls_enabled'])
        self.assertEqual(state['graph']['nodes'],[])
        self.assertEqual(client.get('/api/settings').json()['agents'],[])
        self.assertEqual(client.post('/api/settings/monitoring',json={'interval_minutes':30}).status_code,200)
        self.assertEqual(client.post('/api/network/scan',json={}).status_code,404)
        self.assertEqual(client.post('/api/myuplink/alarms/reset',json={}).status_code,404)
        self.assertEqual(client.get('/api/v1/state').status_code,401)

    def test_demo_cannot_connect_or_control(self):
        client, state = self.signed_in(SampleHome(self.root))
        self.assertTrue(state['demo'])
        self.assertFalse(state['deployment']['controls_enabled'])
        for path in ('myuplink/change','myuplink/credentials','solarman/connect','smartlife/refresh'):
            self.assertEqual(client.post('/api/'+path,json={}).status_code,403)
        self.assertTrue(client.get('/api/history?device=pump-circuit-1').json()['metrics'])

    def test_existing_install_is_never_reinitialized(self):
        before = (self.root/'session.key').read_bytes()
        with self.assertRaises(ValueError):
            initialize(self.root,PASSWORD)
        self.assertEqual(before,(self.root/'session.key').read_bytes())
