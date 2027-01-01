"""Isolated production boundary tests; no real credentials or device traffic."""
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock
import sqlite3
from dataclasses import replace

from fastapi.testclient import TestClient
from network_dashboard.config import Settings
from network_dashboard.security import hash_password, token_hash
from network_dashboard.web import create_app
from network_dashboard.repository import Repository, CommandConflict


class ProductionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        (self.root/'password').write_text(hash_password('owner-password-fixture'))
        (self.root/'secret').write_bytes(b'separate-session-secret-fixture-32bytes')
        self.token='agent-token-fixture-long-value'
        self.rows=[{'id':'hermes','token_sha256':token_hash(self.token),'read':True,
                    'devices':['pump-circuit-2'],'actions':{}}]
        self.policy=self.root/'policy.json';self.save_policy()
        for path in (self.root/'password',self.root/'secret',self.policy):path.chmod(0o600)
        self.settings=Settings(self.root,'http://testserver',self.root/'password',self.root/'secret',self.policy,False)
        self.runtime=Mock(demo=False)
        self.runtime.state.return_value={'generated_at':'now','graph':{'nodes':[
            {'id':'pump-circuit-2','name':'Floors'},{'id':'private-router','name':'Never visible'}]}}
        self.runtime.myuplink.state.return_value={'saved':False,'devices':[]}
        self.runtime.execute_action.return_value={'status':'verified','readback':2}
        self.runtime.history.return_value=[];self.runtime.alerts.return_value=[]
        self.app=create_app(self.settings,self.runtime);self.client=TestClient(self.app)

    def tearDown(self):
        self.client.close();self.tmp.cleanup()

    def save_policy(self):self.policy.write_text(json.dumps({'version':1,'principals':self.rows}))

    def agent_headers(self):return {'Authorization':'Bearer '+self.token}

    def login(self):
        r=self.client.post('/api/auth/login',json={'password':'owner-password-fixture'},headers={'Origin':'http://testserver','X-Dashboard-Request':'1'})
        self.assertEqual(r.status_code,200)
        cookie=r.headers['set-cookie'];self.assertIn('HttpOnly',cookie);self.assertIn('SameSite=strict',cookie)
        s=self.client.get('/api/auth/session',headers={'X-Dashboard-Request':'1'}).json()
        return {'Origin':'http://testserver','X-Dashboard-Request':'1','X-Dashboard-Token':s['request_token']}

    def test_unauthenticated_access_and_proxy_spoofing_denied(self):
        self.assertEqual(self.client.get('/',follow_redirects=False).status_code,303)
        self.assertEqual(self.client.get('/api/state',headers={'X-Dashboard-Request':'1'}).status_code,401)
        self.assertEqual(self.client.get('/api/state',headers={'X-Forwarded-User':'owner'}).status_code,401)
        self.assertEqual(self.client.get('/healthz',headers={'Host':'attacker.example'}).status_code,403)
        self.assertEqual(self.client.get('/healthz',headers={'Sec-Fetch-Site':'cross-site'}).status_code,403)
        self.runtime.execute_action.assert_not_called()
