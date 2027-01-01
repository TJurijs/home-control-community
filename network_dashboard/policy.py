"""Explicit machine permissions. Unknown principals/actions are denied."""
import hmac
import json
import math
import re
import secrets
import threading
from .security import token_hash
from .config import private_file
from .capabilities import validate_rule, can_read
from .alarm_reset import RESET_ACTION, identity

AGENT_ACTIONS = frozenset({'myuplink.refresh', 'myuplink.change', RESET_ACTION,'smartlife.refresh', 'smartlife.control', 'network.refresh', 'internet.set'})


class PolicyError(ValueError):
    def __init__(self,message,code=None,details=None):
        super().__init__(message);self.code,self.details=code,details or {}

    def detail(self):
        return {'error':str(self),'code':self.code,'details':self.details} if self.code else str(self)


class AgentPolicy:
    def __init__(self, path=None, managed_path=None):
        self.path = path
        self.managed_path=managed_path
        self.lock=threading.RLock()

    def load(self):
        data={'version':1,'principals':[]}
        if self.path:
            private_file(self.path)
            data = json.loads(self.path.read_text())
        if self.managed_path and self.managed_path.exists():
            private_file(self.managed_path)
            managed=json.loads(self.managed_path.read_text())
            if set(managed)!={'version','principals'} or managed['version']!=1 or not isinstance(managed['principals'],list):raise PolicyError('Invalid managed agent policy.')
            if not isinstance(data,dict) or set(data)!={'version','principals'} or not isinstance(data['principals'],list):raise PolicyError('Invalid agent policy.')
            data={**data,'principals':data['principals']+managed['principals']}
        if not isinstance(data, dict) or set(data) != {'version', 'principals'} or data['version'] != 1 or not isinstance(data['principals'], list):
            raise PolicyError('Invalid agent policy.')
        ids = set()
        digests = set()
        for row in data['principals']:
            if not isinstance(row, dict) or set(row) - {'id', 'token_sha256', 'devices', 'actions', 'read', 'enabled', 'requests_per_minute','read_scopes','rules','state_fields'}:
                raise PolicyError('Invalid agent identity.')
            if not isinstance(row.get('id'), str) or not row['id'] or row['id'] in ids:
                raise PolicyError('Duplicate or missing agent identity.')
            ids.add(row['id'])
            if any(key in row and type(row[key]) is not bool for key in ('read','enabled')):
                raise PolicyError('Read and enabled flags must be boolean.')
            if 'requests_per_minute' in row and (type(row['requests_per_minute']) is not int or not 1<=row['requests_per_minute']<=600):
                raise PolicyError('Agent request limit must be an integer between 1 and 600 per minute.')
            digest = row.get('token_sha256', '')
            if not isinstance(digest, str) or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
                raise PolicyError('Invalid agent token digest.')
            if digest in digests:
                raise PolicyError('An agent token cannot identify multiple principals.')
            digests.add(digest)
            if not isinstance(row.get('devices'), list) or not all(isinstance(v, str) for v in row['devices']):
                raise PolicyError('Agent devices must be explicit.')
            if 'read_scopes' in row:
                scopes=row['read_scopes']
                if not isinstance(scopes,dict) or any(d not in row['devices'] or not isinstance(v,list) or not v or not all(s in ('state','history','alerts') for s in v) for d,v in scopes.items()):raise PolicyError('Invalid read permissions.')
            if 'rules' in row:
                if not isinstance(row['rules'],list) or len(row['rules'])>128:raise PolicyError('Invalid control permissions.')
                seen=set()
                for rule in row['rules']:
                    try:validate_rule(rule)
                    except ValueError as error:raise PolicyError(str(error)) from None
                    key=(rule['device'],rule['action'],rule['field'])
                    if key in seen or not can_read(row,rule['device'],'state'):raise PolicyError('Control requires unique, readable device permissions.')
                    seen.add(key)
            if 'state_fields' in row:
                if not isinstance(row['state_fields'],dict) or set(row['state_fields'])!={d for d in row['devices'] if can_read(row,d,'state')}:
                    raise PolicyError('Invalid parameter read permissions.')
                if any(not isinstance(v,list) or not v or not all(isinstance(k,str) and 1<=len(k)<=64 for k in v) for v in row['state_fields'].values()):
                    raise PolicyError('Invalid parameter read permissions.')
                for rule in row.get('rules',[]):
                    required={'smartlife.control':'target','myuplink.change':'settings.'+rule['field'],'internet.set':'internet_access',RESET_ACTION:'status'}[rule['action']]
                    if required not in row['state_fields'].get(rule['device'],[]):raise PolicyError('Control requires its parameter read permission.')
            for rule in row.get('rules',[]):
                if rule['action']==RESET_ACTION and not can_read(row,'heat-pump','alerts'):raise PolicyError('Alarm reset requires pump alarm reads.')
            actions = row.get('actions', {})
            if not isinstance(actions, dict) or set(actions) - AGENT_ACTIONS:
                raise PolicyError('Unsupported agent action.')
            for action, rule in actions.items():
                if action==RESET_ACTION:raise PolicyError('Alarm reset requires an explicit always-approved control grant.')
                if not isinstance(rule, dict) or set(rule) - {'devices', 'fields', 'min', 'max', 'max_delta', 'cooldown_seconds', 'daily_limit'}:
                    raise PolicyError('Invalid action constraints.')
                if not isinstance(rule.get('devices'), list) or not all(isinstance(v, str) for v in rule['devices']):
                    raise PolicyError('Action devices must be explicit.')
                for key in ('min', 'max', 'max_delta', 'cooldown_seconds', 'daily_limit'):
                    if key in rule and (type(rule[key]) not in (int, float) or not math.isfinite(rule[key])):
                        raise PolicyError('Invalid numeric constraint.')
                if action in {'myuplink.change', 'smartlife.control'} and not {'fields', 'min', 'max', 'max_delta', 'cooldown_seconds', 'daily_limit'} <= set(rule):
                    raise PolicyError('Writes require complete bounded policy.')
                if 'fields' in rule and (not isinstance(rule['fields'], list) or not all(isinstance(v, str) for v in rule['fields'])):
                    raise PolicyError('Invalid allowed fields.')
                if rule.get('min', 0) > rule.get('max', 0) or any(rule.get(k, 0) < 0 for k in ('max_delta', 'cooldown_seconds', 'daily_limit')):
                    raise PolicyError('Invalid policy limits.')
                if 'daily_limit' in rule and type(rule['daily_limit']) is not int:
                    raise PolicyError('Daily limits must be whole counts.')
        return data['principals']

    def managed_ids(self):
        if not self.managed_path or not self.managed_path.exists():return set()
        private_file(self.managed_path)
        return {p['id'] for p in json.loads(self.managed_path.read_text())['principals']}

    def create_reader(self,ident,devices):
        with self.lock:
            rows=self.load()
            if not self.managed_path or not isinstance(ident,str) or not re.fullmatch('[A-Za-z0-9_-]{1,48}',ident):raise PolicyError('Use an agent name with 1–48 letters, numbers, underscores or hyphens.')
            if len(rows)>=32 or any(p['id']==ident for p in rows):raise PolicyError('Agent name already exists or limit reached.')
            if not isinstance(devices,list) or not 1<=len(devices)<=128 or not all(isinstance(d,str) for d in devices):raise PolicyError('Choose the devices this agent can read.')
            token=secrets.token_urlsafe(48)
            managed=self.managed_ids()
            values=[p for p in rows if p['id'] in managed]
            values.append({'id':ident,'token_sha256':token_hash(token),'read':True,'enabled':True,'devices':sorted(set(devices)),'actions':{},'requests_per_minute':120})
            from .storage import atomic_write
            atomic_write(self.managed_path,json.dumps({'version':1,'principals':values}).encode())
            return token

    def revoke(self,ident):
        with self.lock:
            rows=self.load();managed=self.managed_ids()
            if ident not in managed:raise PolicyError('This agent is managed by server policy.')
            values=[dict(p,enabled=False) if p['id']==ident else p for p in rows if p['id'] in managed]
            from .storage import atomic_write
            atomic_write(self.managed_path,json.dumps({'version':1,'principals':values}).encode())

    def configure(self,configuration,*,create=False):
        with self.lock:
            rows=self.load();managed=self.managed_ids();ident=configuration['id']
            if not self.managed_path or not isinstance(ident,str) or not re.fullmatch('[A-Za-z0-9_-]{1,48}',ident):raise PolicyError('Use 1–48 letters, numbers, underscores or hyphens for the agent name.')
            old=next((p for p in rows if p['id']==ident),None)
            if create and (old or len(rows)>=32):raise PolicyError('Agent already exists or limit reached.')
            if not create and (not old or ident not in managed or not old.get('enabled',True)):raise PolicyError('Only active dashboard-managed agents can be edited.')
            token=secrets.token_urlsafe(48) if create else None
            row={**configuration,'enabled':True,'token_sha256':token_hash(token) if create else old['token_sha256']}
            for rule in row.get('rules',[]):validate_rule(rule)
            values=[p for p in rows if p['id'] in managed and p['id']!=ident]+[row]
            from .storage import atomic_write
            atomic_write(self.managed_path,json.dumps({'version':1,'principals':values}).encode())
            return token

    def authenticate(self, token):
        digest = token_hash(token)
        for row in self.load():
            if hmac.compare_digest(digest, row['token_sha256']) and row.get('enabled', True):
                return row
        return None

    def authorize(self, principal, action, device, payload, *, approved=False):
        if action not in AGENT_ACTIONS or device not in principal['devices']:
            raise PolicyError('Action or device is not permitted.')
        if action=='internet.set' and 'rules' not in principal:raise PolicyError('Internet control requires an explicit capability grant.')
        if 'rules' in principal:
            field=payload.get('code') if action=='smartlife.control' else payload.get('field')
            rule=next((r for r in principal['rules'] if r['device']==device and r['action']==action and r['field']==field),None)
            if not rule:raise PolicyError('This control is not permitted.')
            key='code' if action=='smartlife.control' else 'field'
            if set(payload)!={key,'value','expected'}:raise PolicyError('Expected one setting, value and expected current value.')
            rule={**rule,'devices':[device],'fields':[field]}
        else:rule = principal.get('actions', {}).get(action)
        if not rule or device not in rule['devices']:
            raise PolicyError('Action or device is not permitted.')
        can_approve=bool(rule.get('approval_required') or rule.get('approval_on_exceed'))
        if approved and not can_approve:raise PolicyError('Approval permission is no longer available.')
        if action==RESET_ACTION:
            if not rule.get('approval_required') or not can_read(principal,'heat-pump','alerts'):raise PolicyError('Alarm reset requires an explicit owner-approved grant and alarm reads.')
            try:identity(payload.get('value'),payload.get('expected'))
            except ValueError as error:raise PolicyError(str(error)) from None
            rule={**rule,'approval_reasons':[{'code':'experimental_alarm_reset','message':'Experimental reset: the numeric alarm code is tried first. The occurrence ID is tried only after an explicit parameter-format rejection before dispatch. Any accepted or uncertain outcome stops. A real fault reset has not been verified.','details':{}}]}
        if action=='internet.set':
            if payload.get('field')!='blocked' or type(payload.get('value')) is not bool or type(payload.get('expected')) is not bool:
                raise PolicyError('Internet access requires a boolean value and expected current state.')
        if action in {'myuplink.change', 'smartlife.control'}:
            field = payload.get('field') if action == 'myuplink.change' else payload.get('code')
            value, expected = payload.get('value'), payload.get('expected')
            if field not in rule['fields'] or type(value) not in (int, float) or type(expected) not in (int, float):
                raise PolicyError('A numeric allowed setting and expected value are required.')
            if not math.isfinite(value) or not math.isfinite(expected):raise PolicyError('Setting and expected value must be finite.')
            reasons=[]
            if not rule['min'] <= value <= rule['max']:
                reasons.append(PolicyError(f"Requested value {value} is outside this token's automatic range {rule['min']} to {rule['max']}.",'value_out_of_range',{'requested':value,'min':rule['min'],'max':rule['max']}))
            if rule['max_delta']!=-1 and abs(value-expected)>rule['max_delta']:
                reasons.append(PolicyError(f"Requested change of {abs(value-expected)} exceeds this token's automatic maximum step of {rule['max_delta']}.",'max_change_exceeded',{'requested_change':abs(value-expected),'max_delta':rule['max_delta']}))
            if reasons and not approved:
                if not can_approve:raise reasons[0]
                rule={**rule,'approval_reasons':[{'code':e.code,'message':str(e),'details':e.details} for e in reasons]}
        return rule
