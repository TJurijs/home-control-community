"""Shared, explicit capabilities for owner configuration and agent enforcement."""
from copy import deepcopy
import math
import re
from .alarm_reset import RESET_ACTION, RESET_LIMITS, identity

READ_SCOPES=[{'id':'state','label':'Current readings'},{'id':'history','label':'History'},{'id':'alerts','label':'Alerts'}]
LIMIT_KEYS={'min','max','max_delta','cooldown_seconds','daily_limit'}
OPERATIONS=[('GET','/api/v1/capabilities','Discover permissions and permitted device controls.'),
 ('GET','/api/v1/devices','List permitted devices, parameters and control limits.'),
 ('GET','/api/v1/state','Read permitted parameters from the latest collection.'),
 ('GET','/api/v1/history','Read history using device, optional metric and limit (1–1000).'),
 ('GET','/api/v1/alerts','Read permitted alerts.'),
 ('GET','/api/v1/pump-alarms','Read actual pump alarms and recent vendor history.'),
 ('GET','/api/v1/reference','Read installation facts or search the owner manual.'),
 ('POST','/api/v1/commands','Submit one permitted command with an Idempotency-Key.'),
 ('GET','/api/v1/commands/{ident}','Read the outcome of this agent’s command.')]
STATUS_FIELDS=['status','online','host','mac','connection','band','ssid','signal','circuit','presence','attachment_confirmed','last_confirmed_at']
IDENTITY_FIELDS=['id','name','kind','checked_at','last_seen','reported_at','freshness']


def number(value):return type(value) in (int,float) and math.isfinite(value)


def public_node(node):
    """No arbitrary connector details or credentials cross the API."""
    fields={*IDENTITY_FIELDS,*STATUS_FIELDS,'settings','target','supply','return','outside','temperature',
        'operating','phases','total_power','compressor_phase','scope','configured_limit','battery',
        'solar_power_kw','solar_today_kwh','solar_day',
        'mode','power','child_lock','valve','heating','sensor_assignment','internet_blocked','internet_observed_blocked','block_verified','block_changed_at'}
    value=deepcopy({k:v for k,v in node.items() if k in fields})
    if node.get('id','').startswith('client-'):value.setdefault('internet_blocked',False)
    if node.get('managed'):
        radios=node.get('details',{}).get('wireless_radios',[])
        value['wireless_networks']=[{k:v for k,v in r.items() if k in {'name','ssid','band','frequency','channel','disabled','running'} and type(v) in (str,int,float,bool)} for r in radios if isinstance(r,dict)]
    return value


def internet_eligible(node,state):
    return False


def catalog(state):
    result=[];enabled=state.get('deployment',{}).get('controls_enabled',False)
    for node in state.get('graph',{}).get('nodes',[]):
        if node.get('id')=='internet':continue
        group='routers' if node.get('managed') else 'tuya' if node.get('smartlife') else 'heating' if node.get('heatpump_child') or node.get('id')=='heat-pump' else 'network'
        controls=[];readings=[]
        def reading(ident,label,fields=None,icon='activity',reported=True):
            readings.append({'id':ident,'label':label,'fields':fields or [ident],'icon':icon,'reported':reported})
        reading('status','Status & connection',STATUS_FIELDS,'connection')
        if node.get('managed'):reading('wireless_networks','Wi-Fi networks',icon='router')
        for field,label,icon in [('temperature','Temperature','thermostat'),('target','Target temperature','target'),('battery','Battery','battery'),('mode','Operating mode','activity'),('power','Power state','power'),('child_lock','Child lock','lock'),('valve','Valve state','activity'),('heating','Heating state','heatpump')]:
            if node.get('kind')=='heatingcurve' and field=='target':continue
            # Missing values must not invalidate an owner's open permission draft.
            if field in node or node.get('kind')=='thermostat' and field in {'temperature','target'}:
                reading(field,label,icon=icon,reported=node.get(field) is not None)
        if node.get('kind')=='heatingcurve':
            for field,label,icon in [('settings.offset','Curve offset','heatingcurve'),('settings.slope','Curve slope','heatingcurve'),('target','Target supply','target'),('supply','Supply temperature','thermostat'),('return','Return temperature','thermostat'),('outside','Outdoor temperature','outdoor'),('operating','Pump operation','activity')]:
                if not any(r['id']==field for r in readings):reading(field,label,[field,'sensor_assignment'] if field in {'supply','return'} else None,icon)
        if node.get('kind')=='electrical':reading('electrical_load','Phase currents & power',['phases','total_power','compressor_phase','scope','configured_limit'],'electrical')
        if node.get('solar'):
            reading('solar_power_kw', 'Solar generation (kW)', icon='electrical', reported=node.get('solar_power_kw') is not None)
            reading('solar_today_kwh', 'Today’s production (kWh)', ['solar_today_kwh','solar_day'],
                    icon='activity', reported=node.get('solar_today_kwh') is not None)
        eligible=internet_eligible(node,state)
        if eligible:reading('internet_access','Internet access',['internet_blocked','internet_observed_blocked','block_verified','block_changed_at'],'internet')
        def add(ident,label,action,field,minimum,maximum,step,unit,read_field,kind='number'):
            if not number(minimum) or not number(maximum) or minimum>maximum:return
            defaults={'min':minimum,'max':maximum,'max_delta':1,'cooldown_seconds':60 if kind=='boolean' else 900 if group=='tuya' else 3600,'daily_limit':12 if group=='tuya' or kind=='boolean' else 4}
            if group=='tuya' and action=='smartlife.control' and max(minimum,15)<=min(maximum,27):
                defaults.update(min=max(minimum,15),max=min(maximum,27),max_delta=-1,cooldown_seconds=-1,daily_limit=24)
            controls.append({'id':ident,'label':label,'action':action,'field':field,'type':kind,'read_field':read_field,'min':minimum,'max':maximum,'step':step if number(step) and step>0 else 1,'unit':unit,
                'defaults':defaults})
        if enabled and node.get('smartlife') and node.get('kind')=='thermostat':
            spec=node.get('controls',{}).get('temp_set',{})
            if spec.get('type')=='number':
                if not any(r['id']=='target' for r in readings):reading('target','Target temperature',icon='target')
                add('target_temperature','Target temperature','smartlife.control','temp_set',spec.get('min'),spec.get('max'),spec.get('step'),'°C','target')
        if enabled and node.get('kind')=='heatingcurve':
            for field,label in (('offset','Curve offset'),('slope','Curve slope')):
                spec=node.get('settings',{}).get(field,{})
                if spec.get('writable') is True:add('curve_'+field,label,'myuplink.change',field,spec.get('minValue',-10 if field=='offset' else 0),spec.get('maxValue',10 if field=='offset' else 15),spec.get('stepValue',1),'steps','settings.'+field)
        if enabled and eligible:add('internet_access','Block / unblock internet','internet.set','blocked',0,1,1,'','internet_access','boolean')
        result.append({'id':node['id'],'name':node.get('name',node['id']),'kind':node.get('kind','device'),'group':group,'reads':[r['id'] for r in READ_SCOPES],'readings':readings,'controls':controls,'configuration_control':False if node.get('managed') else None})
    return {'version':2,'read_scopes':READ_SCOPES,'devices':result}


def validate_rule(rule):
    if not isinstance(rule,dict) or set(rule)-{'device','action','field',*LIMIT_KEYS,'approval_required','approval_on_exceed'} or not {'device','action','field',*LIMIT_KEYS}<=set(rule):raise ValueError('Invalid control permission.')
    if 'approval_required' in rule and type(rule['approval_required']) is not bool:raise ValueError('Invalid approval mode.')
    if 'approval_on_exceed' in rule and (type(rule['approval_on_exceed']) is not bool or rule['approval_on_exceed'] and rule.get('action') not in {'smartlife.control','myuplink.change'}):raise ValueError('Approval fallback is available for temperature and curve controls only.')
    if not all(isinstance(rule[k],str) and 1<=len(rule[k])<=128 for k in ('device','action','field')):raise ValueError('Invalid control target.')
    allowed={'smartlife.control':{'temp_set'},'myuplink.change':{'offset','slope'},'internet.set':{'blocked'},RESET_ACTION:{'alarm'}}
    if rule['action'] not in allowed or rule['field'] not in allowed[rule['action']]:raise ValueError('Unsupported control action or parameter.')
    if not all(number(rule[k]) for k in LIMIT_KEYS) or rule['min']>rule['max'] or not (rule['max_delta']==-1 or rule['max_delta']>0):raise ValueError('Choose a valid range and maximum change, or -1 for no step limit.')
    if rule['action']=='internet.set' and (rule['min'],rule['max'],rule['max_delta'])!=(0,1,1):raise ValueError('Invalid internet-access constraints.')
    if rule['action']==RESET_ACTION and (rule['device']!='heat-pump' or rule.get('approval_required') is not True or rule.get('approval_on_exceed') or {k:rule[k] for k in LIMIT_KEYS}!=RESET_LIMITS):
        raise ValueError('Alarm reset requires its separate always-approved experimental grant and fixed reset safeguards.')
    if type(rule['daily_limit']) is not int or not 1<=rule['daily_limit']<=1000 or type(rule['cooldown_seconds']) is not int or not -1<=rule['cooldown_seconds']<=86400:raise ValueError('Choose a cooldown and daily limit within the supported range.')


CONTROL_IDENTITIES = {('smartlife.control', 'temp_set'): 'target_temperature',
                      ('myuplink.change', 'offset'): 'curve_offset',
                      ('myuplink.change', 'slope'): 'curve_slope',
                      (RESET_ACTION,'alarm'):'alarm_reset',
                      ('internet.set', 'blocked'): 'internet_access'}


def editable_catalog(state, previous):
    schema = catalog(state)
    known = {d['id']: d for d in schema['devices']}
    for device, scopes in previous.get('read_scopes', {}).items():
        if device not in known:
            node = {'id': device, 'name': device + ' (unavailable)', 'kind': 'device',
                    'group': 'network', 'reads': list(scopes), 'readings': [], 'controls': [], 'unavailable': True}
            schema['devices'].append(node)
            known[device] = node
        node = known[device]
        fields = {r['id'] for r in node['readings']}
        for field in previous.get('state_fields', {}).get(device, []):
            if field not in fields:
                node['readings'].append({'id': field, 'label': field + ' (unavailable)', 'fields': [field], 'reported': False})
    for rule in previous.get('rules', []):
        node = known.get(rule['device'])
        if node is None:
            continue
        ident = CONTROL_IDENTITIES[(rule['action'], rule['field'])]
        if any(c['id'] == ident for c in node['controls']):
            continue
        read_field = {'smartlife.control': 'target', 'myuplink.change': 'settings.' + rule['field'], 'internet.set': 'internet_access',RESET_ACTION:'status'}[rule['action']]
        node['controls'].append({'id': ident, 'label': ident + ' (retained; unavailable)',
            'action': rule['action'], 'field': rule['field'], 'type': 'alarm_reset' if rule['action']==RESET_ACTION else 'number', 'read_field': read_field,
            'min': rule['min'], 'max': rule['max'], 'step': 1, 'unit': '', 'unavailable': True,
            'defaults': {k: rule[k] for k in LIMIT_KEYS}})
    return schema


def compile_permissions(payload,state,previous=None):
    if not isinstance(payload,dict):raise ValueError('Invalid permission configuration.')
    version=payload.get('schema_version');keys={'schema_version','id','read_scopes','controls','requests_per_minute'}
    if type(version) is not int or version not in (1,2) or set(payload)!=keys|({'state_fields'} if version==2 else set()):raise ValueError('Invalid permission configuration.')
    known={d['id']:d for d in (editable_catalog(state,previous) if previous else catalog(state))['devices']};reads=payload['read_scopes'];controls=payload['controls'];rate=payload['requests_per_minute'];fields=payload.get('state_fields')
    if type(rate) is not int or not 1<=rate<=600:raise ValueError('Request limit must be 1–600 per minute.')
    if not isinstance(reads,dict) or len(reads)>128 or not isinstance(controls,list) or len(controls)>128:raise ValueError('Too many permissions.')
    for device,scopes in reads.items():
        if device not in known or not isinstance(scopes,list) or not scopes or not all(s in known[device]['reads'] for s in scopes) or len(set(scopes))!=len(scopes):raise ValueError('Unknown device or read permission.')
    if version==2:
        if not isinstance(fields,dict) or set(fields)!={d for d,s in reads.items() if 'state' in s}:raise ValueError('Choose the parameters this agent can read.')
        for device,values in fields.items():
            available={r['id'] for r in known[device]['readings']}
            if not isinstance(values,list) or not values or not all(isinstance(v,str) and v in available for v in values) or len(set(values))!=len(values):raise ValueError('Unknown or duplicate read parameter.')
    rules=[];seen=set()
    for item in controls:
        if not isinstance(item,dict) or set(item)-{'device','capability','limits','approval_required','approval_on_exceed'} or not {'device','capability','limits'}<=set(item):raise ValueError('Invalid control permission.')
        if 'approval_required' in item and type(item['approval_required']) is not bool:raise ValueError('Invalid approval mode.')
        device=item['device'];ident=item['capability']
        if not isinstance(device,str) or not isinstance(ident,str) or device not in known:raise ValueError('Unknown control target.')
        cap=next((c for c in known[device]['controls'] if c['id']==ident),None)
        if not cap or (device,ident) in seen:raise ValueError('Unknown or duplicate control permission.')
        seen.add((device,ident))
        if 'state' not in reads.get(device,[]) or version==2 and cap['read_field'] not in fields.get(device,[]):raise ValueError('Control also requires reading its current parameter.')
        if not isinstance(item['limits'],dict) or set(item['limits'])!=LIMIT_KEYS:raise ValueError('Complete the control limits.')
        rule={'device':device,'action':cap['action'],'field':cap['field'],**item['limits'],**{k:item[k] for k in ('approval_required','approval_on_exceed') if k in item}};validate_rule(rule)
        if cap['action']==RESET_ACTION and 'alerts' not in reads.get(device,[]):raise ValueError('Alarm reset also requires the pump alarm read permission.')
        if cap.get('unavailable') and rule not in (previous or {}).get('rules', []):
            raise ValueError('Unavailable controls may only retain their existing limits or be removed.')
        if rule['min']<cap['min'] or rule['max']>cap['max']:raise ValueError('Permission range exceeds device capabilities.')
        rules.append(rule)
    devices=sorted(set(reads)|{r['device'] for r in rules})
    if not devices:raise ValueError('Choose at least one permission.')
    return {'id':payload['id'],'devices':devices,'read':bool(reads),'actions':{},'read_scopes':reads,'rules':rules,'requests_per_minute':rate,**({'state_fields':fields} if version==2 else {})}


def can_read(principal,device,scope):
    if not principal.get('read') or device not in principal['devices']:return False
    return scope in principal['read_scopes'].get(device,[]) if 'read_scopes' in principal else True


def project_state(principal,node,device_schema):
    value=public_node(node)
    if 'state_fields' not in principal:return value
    allowed=set(principal['state_fields'].get(node['id'],[]));result={k:v for k,v in value.items() if k in IDENTITY_FIELDS}
    for reading in device_schema['readings']:
        if reading['id'] not in allowed:continue
        for path in reading['fields']:
            key,_,child=path.partition('.')
            if key not in value:continue
            if child:
                if isinstance(value[key],dict) and child in value[key]:result.setdefault(key,{})[child]=value[key][child]
            else:result[key]=value[key]
    return result


def visible_catalog(principal,state):
    schema=catalog(state);result=[]
    for d in schema['devices']:
        if d['id'] not in principal['devices']:continue
        d['reads']=[r for r in d['reads'] if can_read(principal,d['id'],r)]
        d['readings']=[r for r in d['readings'] if 'state' in d['reads'] and ('state_fields' not in principal or r['id'] in principal['state_fields'].get(d['id'],[]))]
        if 'rules' in principal:
            allowed={(r['device'],r['action'],r['field']):r for r in principal['rules']}
            d['controls']=[{**c,**{k:allowed[(d['id'],c['action'],c['field'])].get(k,False) for k in ('approval_required','approval_on_exceed')},'limits':{k:allowed[(d['id'],c['action'],c['field'])][k] for k in LIMIT_KEYS}} for c in d['controls'] if (d['id'],c['action'],c['field']) in allowed]
        else:
            d['controls']=[c for c in d['controls'] if d['id'] in principal.get('actions',{}).get(c['action'],{}).get('devices',[]) and c['field'] in principal['actions'][c['action']].get('fields',[])]
            for c in d['controls']:c['limits']={k:principal['actions'][c['action']][k] for k in LIMIT_KEYS}
        for c in d['controls']:
            c.pop('defaults',None)
            if not (c.get('approval_on_exceed') or c.get('approval_required')):
                c['min']=max(c['min'],c['limits']['min']);c['max']=min(c['max'],c['limits']['max'])
        if d['reads'] or d['controls']:result.append(d)
    return {**schema,'devices':result}


def check_current_control(state,device,action,payload):
    field=payload.get('code') if action=='smartlife.control' else payload.get('field')
    cap=next((c for d in catalog(state)['devices'] if d['id']==device for c in d['controls'] if c['action']==action and c['field']==field),None);value=payload.get('value')
    if action==RESET_ACTION and cap and cap['type']=='alarm_reset':
        identity(value,payload.get('expected'));return
    if cap and cap['type']=='boolean':
        if type(value) is bool:return
        raise ValueError('Internet access requires a boolean value.')
    if not cap or not number(value) or not cap['min']<=value<=cap['max'] or abs((value-cap['min'])/cap['step']-round((value-cap['min'])/cap['step']))>1e-7:raise ValueError('This value is outside the device’s currently available control capability.')
