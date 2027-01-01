"""Authenticated production boundary. Legacy loopback server remains separate."""
from contextlib import asynccontextmanager
import hashlib
import hmac
import json
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from .config import Settings
from .policy import AgentPolicy, PolicyError
from .repository import Repository, CommandConflict
from .security import LoginLimiter, MachineLimiter, csrf_token, token_hash, verify_password
from .storage import private_directory, validate_backend
from .capabilities import editable_catalog, catalog, compile_permissions, can_read, visible_catalog, check_current_control, project_state, OPERATIONS
from .alarm_reset import RESET_ACTION, RESET_LIMITS, cached_selection, ResetRefused
from .solarman import DEVICE as SOLAR_DEVICE, SolarError

STATIC = Path(__file__).resolve().parent/'static'
COOKIE = 'home_session'
ASSETS = {'/':'index.html','/app.js':'app.js','/app.css':'app.css','/favicon.svg':'favicon.svg',
          '/heating.js':'heating.js','/charts.css':'charts.css',
          '/tile-history.js':'tile-history.js','/command-ui.js':'command-ui.js','/command-ui.css':'command-ui.css'}
ASSETS.update({'/agent-permissions':'agent-permissions.html','/agent-permissions.js':'agent-permissions.js',
               '/agents.css':'agents.css','/api-docs':'api-docs.html','/api-docs.js':'api-docs.js',
               '/approvals':'approvals.html','/approvals.js':'approvals.js'})

def agent_authorizations(principal, schema):
    """Safe owner summary of saved grants, including devices absent from today's graph."""
    known={d['id']:d for d in schema['devices']}
    groups={ident:{'id':ident,'label':label,'icon':symbol,'devices':[]} for ident,label,symbol in
            [('heating','Heating','heatpump'),('tuya','Tuya devices','gateway'),
             ('routers','Routers & access points','router'),('network','Other devices','desktop')]}
    labels={'status':'Status & connection','temperature':'Temperature','target':'Target temperature',
            'battery':'Battery','mode':'Operating mode','power':'Power state','child_lock':'Child lock',
            'valve':'Valve state','heating':'Heating state','settings.offset':'Curve offset',
            'settings.slope':'Curve slope','supply':'Supply temperature','return':'Return temperature',
            'outside':'Outdoor temperature','operating':'Pump operation','electrical_load':'Phase currents & power',
            'wireless_networks':'Wi-Fi networks','internet_access':'Internet access'}
    control_labels={('smartlife.control','temp_set'):('Target temperature','°C','number'),
                    ('myuplink.change','offset'):('Curve offset','steps','number'),
                    ('myuplink.change','slope'):('Curve slope','steps','number'),
                    ('internet.set','blocked'):('Block / unblock internet','','boolean'),
                    (RESET_ACTION,'alarm'):('Alarm reset (experimental)','','alarm_reset')}
    refresh_labels={'network.refresh':'Refresh network readings','smartlife.refresh':'Refresh Smart Life readings',
                    'myuplink.refresh':'Refresh pump readings'}
    count=0
    for ident in dict.fromkeys(principal['devices']):
        device=known.get(ident)
        inferred='heating' if ident=='heat-pump' or ident.startswith('pump-') and ident!='pump-extender' else 'tuya' if ident.startswith('tuya-') else 'routers' if ident in {'lte-router','pc-router','downstairs-router','pump-extender'} else 'network'
        group=device.get('group','network') if device else inferred
        readings={r['id']:r['label'] for r in device.get('readings',[])} if device else labels
        reads=[]
        if can_read(principal,ident,'state'):
            fields=principal.get('state_fields',{}).get(ident) if 'state_fields' in principal else None
            reads=[readings.get(field,labels.get(field,'Saved parameter: '+field)) for field in fields] if fields is not None else ['All current readings']
        reads.extend(label for scope,label in [('history','History'),('alerts','Alerts')] if can_read(principal,ident,scope))
        rules=[r for r in principal.get('rules',[]) if r['device']==ident]
        if 'rules' not in principal:
            for action,rule in principal.get('actions',{}).items():
                if ident not in rule.get('devices',[]):continue
                for field in ([None] if action in refresh_labels else rule.get('fields',[])):
                    rules.append({'action':action,'field':field,**{k:v for k,v in rule.items() if k in {'min','max','max_delta','cooldown_seconds','daily_limit'}}})
        controls=[]
        for rule in rules:
            cap=next((c for c in device.get('controls',[]) if c['action']==rule['action'] and c['field']==rule['field']),None) if device else None
            fallback=control_labels.get((rule['action'],rule['field']),
                (refresh_labels.get(rule['action'],'Saved setting'),'', 'operation'))
            controls.append({'label':cap['label'] if cap else fallback[0],
                'approval_required':rule.get('approval_required',False),'approval_on_exceed':rule.get('approval_on_exceed',False),
                'unit':cap.get('unit','') if cap else fallback[1],'type':cap.get('type','number') if cap else fallback[2],
                'limits':{k:rule[k] for k in ('min','max','max_delta','cooldown_seconds','daily_limit') if k in rule},
                'available':bool(cap) or bool(device and rule['action'] in refresh_labels)})
        count+=len(controls)
        row={'id':ident,'name':device.get('name',ident) if device else ident,
             'kind':device.get('kind','device') if device else 'device','available':device is not None,
             'reads':reads,'controls':controls}
        groups.get(group,groups['network'])['devices'].append(row)
    for group in groups.values():group['devices'].sort(key=lambda d:d['name'].casefold())
    return {'device_count':sum(len(g['devices']) for g in groups.values()),'control_count':count,
            'groups':[g for g in groups.values() if g['devices']]}


def create_app(settings=None, runtime=None):
    settings = (settings or Settings.from_env()).validate()
    private_directory(settings.data_dir)
    policy = AgentPolicy(settings.agent_policy_file, settings.data_dir/'managed-agents.json'); policy.load()
    secret = settings.session_secret_file.read_bytes()
    password_hash = settings.password_hash_file.read_text().strip()
    if not password_hash.startswith('scrypt$16384$8$1$'):
        raise ValueError('Provision an owner password hash with network_dashboard init.')
    managed_runtime=runtime is None
    if managed_runtime:
        validate_backend()
        from .runtime import HomeRuntime
        runtime = HomeRuntime(settings.data_dir, local_devices=settings.local_devices,allow_controls=settings.allow_controls,
                              management_origin=settings.public_origin if settings.management_enabled else None)
    try:
        # Runtime owns the exclusive data-directory lock before this migration
        # can classify interrupted jobs. A second worker must not alter live jobs.
        repo = Repository(settings.data_dir/'operations.sqlite3')
        from .approvals import Approvals
        approvals = Approvals(repo)
        repo.bind_authentication(hashlib.sha256(secret + b'\0' + password_hash.encode()).hexdigest())
    except Exception:
        if managed_runtime:runtime.close()
        raise
    limiter = LoginLimiter()
    login_budget = MachineLimiter()
    from .readiness import PersistenceProbe
    persistence = PersistenceProbe([repo.path] + ([runtime.telemetry.path] if managed_runtime else []))
    machine_limiter = MachineLimiter()
    threads = set()
    thread_lock = threading.Lock()
    network_scan_lock = threading.Lock()
    network_scan_command = [None]

    @asynccontextmanager
    async def lifespan(app):
        try:
            runtime.start_collector(interval=repo.preference('read_interval',settings.poll_seconds))
            yield
        finally:
            try:
                with thread_lock:
                    pending = list(threads)
                for thread in pending:
                    thread.join(timeout=1)
                if any(thread.is_alive() for thread in pending):repo.interrupt_pending()
            finally:
                runtime.close()

    app = FastAPI(title='Home Operations API', version='1.0.0', docs_url=None, redoc_url=None,
                  openapi_url=None, lifespan=lifespan)
    app.state.runtime = runtime; app.state.repository = repo; app.state.settings = settings
    host = urlsplit(settings.public_origin).netloc

    @app.middleware('http')
    async def boundary(request, call_next):
        if getattr(runtime, 'demo', False) and request.method != 'GET' and request.url.path not in {'/api/auth/login','/api/auth/logout'} and not request.url.path.startswith('/api/settings/agents'):
            response = JSONResponse({'error':'Sample data only. Start in live mode for connections and controls.'},status_code=403)
        elif len(request.headers.getlist('host'))!=1 or request.headers.get('host') != host:
            response = JSONResponse({'error':'Unexpected host.'}, status_code=403)
        elif request.headers.get('sec-fetch-site') not in (None, 'same-origin', 'none'):
            response = JSONResponse({'error':'Cross-site access denied.'}, status_code=403)
        elif request.headers.get('transfer-encoding'):
            response = JSONResponse({'error':'Finite request body required.'}, status_code=400)
        elif len(request.headers.getlist('origin'))>1 or len(request.headers.getlist('content-length'))>1:
            response = JSONResponse({'error':'Duplicate origin or request length denied.'}, status_code=400)
        else:
            response = await call_next(request)
        # Extend only an existing, still-valid session; never recreate a revoked
        # session or replace the fresh cookie returned by login/logout.
        current=request.cookies.get(COOKIE,'')
        if response.status_code<400 and current and request.url.path not in {'/api/auth/login','/api/auth/logout'}:
            if repo.session_renew(token_hash(current),settings.session_seconds):
                response.set_cookie(COOKIE,current,httponly=True,secure=settings.secure_cookies,samesite='strict',max_age=settings.session_seconds,path='/')
        response.headers.update({'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
            'Referrer-Policy':'no-referrer','Cross-Origin-Resource-Policy':'same-origin',
            'Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'; object-src 'none'"})
        if settings.secure_cookies:
            response.headers['Strict-Transport-Security']='max-age=31536000'
        return response

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return JSONResponse(exc.detail if isinstance(exc.detail,dict) else {'error':str(exc.detail)}, status_code=exc.status_code,headers=exc.headers)

    def owner(request, mutation=False):
        cookie = request.cookies.get(COOKIE, '')
        if not cookie or not repo.session_valid(token_hash(cookie)):
            raise HTTPException(401,'Sign in to the dashboard.')
        if request.headers.get('x-dashboard-request') != '1':
            raise HTTPException(403,'Dashboard request header required.')
        if mutation:
            if request.headers.get('origin') != settings.public_origin or not hmac.compare_digest(request.headers.get('x-dashboard-token',''), csrf_token(cookie, secret)):
                raise HTTPException(403,'Invalid dashboard request token or origin.')
        return cookie

    def agent(request):
        auth = request.headers.get('authorization','')
        if not auth.startswith('Bearer ') or len(auth)>1024:
            raise HTTPException(401,'Agent token required.')
        try:
            principal = policy.authenticate(auth[7:])
        except (OSError, ValueError):
            raise HTTPException(503,'Agent policy unavailable; access denied.')
        if not principal:
            raise HTTPException(401,'Agent token rejected.')
        if not machine_limiter.allow(principal['id'],principal.get('requests_per_minute',120)):
            details=machine_limiter.rejection(principal['id'],principal.get('requests_per_minute',120))
            raise HTTPException(429,{'error':f"This token has used {details['used']} of {details['limit']} API requests in its one-minute window. Retry in {details['retry_after_seconds']} seconds. No new command was sent.",
                                    'code':'request_rate_limited','details':details},headers={'Retry-After':str(details['retry_after_seconds'])})
        repo.agent_seen(principal['id'])
        return principal

    async def payload(request, maximum=32768):
        if request.headers.get('content-type') != 'application/json':
            raise HTTPException(400,'Expected application/json.')
        try:
            length=int(request.headers.get('content-length','-1'))
            if not 0<length<=maximum:
                raise ValueError()
            raw=b''
            async for chunk in request.stream():
                if len(raw)+len(chunk)>maximum or len(raw)+len(chunk)>length:
                    raise ValueError()
                raw+=chunk
            if len(raw)!=length:
                raise ValueError()
            value=json.loads(raw)
            if not isinstance(value,dict):raise ValueError()
            return value
        except (ValueError, UnicodeError):
            raise HTTPException(400,'Expected a finite JSON object.')

    def launch(command, values):
        actor,action,device=command['actor'],command['action'],command['device']
        def job():
            try:
                if actor.startswith('agent:'):
                    try:
                        current=next((p for p in policy.load() if p['id']==actor[6:] and p.get('enabled',True)),None)
                        if not current:raise PolicyError('Agent no longer active.')
                        approved=approvals.authorized(command['id'])
                        current_rule=policy.authorize(current,action,device,values,approved=approved)
                        if (current_rule.get('approval_required') or current_rule.get('approval_reasons')) and not approved:
                            raise PolicyError('Owner approval is required or has expired.')
                        if 'rules' in current:check_current_control(runtime.state(),device,action,values)
                    except (OSError,ValueError):
                        repo.update(command['id'],'failed',{'message':'Permission or approval is no longer available. No device command sent.'})
                        return
                repo.update(command['id'],'running')
                result=runtime.execute_action(action,device,values)
                result=result if isinstance(result,dict) else {}
                status=result.get('status','completed')
                if status not in ('verified','completed','uncertain','failed'):status='uncertain'
                repo.update(command['id'],status,result)
            except Exception as error:
                from .runtime import RuntimeActionError
                if isinstance(error,RuntimeActionError):
                    repo.update(command['id'],'failed',{'message':str(error)})
                else:
                    repo.update(command['id'],'uncertain',{'message':'Action outcome uncertain. Read current state before another request. No automatic retry.'})
            finally:
                with thread_lock:threads.discard(threading.current_thread())
        thread=threading.Thread(target=job,name='home-command',daemon=True)
        with thread_lock:threads.add(thread)
        thread.start()

    def enqueue(actor, action, device, values, idem, reason, rule=None):
        if not isinstance(idem,str) or not re.fullmatch(r'[A-Za-z0-9_-]{8,128}',idem):
            raise HTTPException(400,'Supply a unique Idempotency-Key (8–128 letters, digits, underscore or hyphen).')
        if not isinstance(reason,str) or not 1<=len(reason)<=500 or any(ord(c)<32 for c in reason):
            raise HTTPException(400,'A short reason is required.')
        canonical=json.dumps([action,device,values,reason],sort_keys=True,allow_nan=False)
        fingerprint=hmac.new(secret,canonical.encode(),hashlib.sha256).hexdigest()
        def propose(reasons):
            try:ident=approvals.create(actor,action,device,idem,fingerprint,reason,values,reasons)
            except CommandConflict as error:raise conflict_response(error)
            record=approvals.record(ident)
            record['approval_url']=settings.public_origin+'/approvals?id='+ident
            return record
        if actor.startswith('agent:') and rule and (rule.get('approval_required') or rule.get('approval_reasons')):
            reasons=rule.get('approval_reasons') or [{'code':'approval_required','message':'Owner approval is required for every change to this control.','details':{}}]
            return propose(reasons)
        try:
            command,new=repo.reserve(actor,action,device,idem,fingerprint,reason,rule)
        except CommandConflict as error:
            if rule and rule.get('approval_on_exceed') and error.code in {'daily_limit_reached','cooldown_active'}:
                return propose([{'code':error.code,'message':str(error),'details':error.details}])
            raise conflict_response(error)
        if new:launch(command,values)
        return command

    def conflict_response(error):
        seconds=error.details.get('retry_after_seconds')
        return HTTPException(409,error.detail(),headers={'Retry-After':str(seconds)} if type(seconds) is int else None)

    @app.get('/healthz')
    @app.get('/health/live')
    def health():return {'status':'ok','api_version':'1'}

    @app.get('/readyz')
    @app.get('/health/ready')
    def ready():
        try:
            settings.validate();policy.load()
            if managed_runtime:validate_backend()
            persistence.check()
        except (OSError,ValueError,sqlite3.Error):
            raise HTTPException(503,'Configuration or persistence unavailable; service is not ready.')
        return {'status':'ready'}

    @app.get('/login')
    def login_page():
        response = FileResponse(STATIC/'login.html')
        browser = secrets.token_urlsafe(24)
        signature = hmac.new(secret, browser.encode(), hashlib.sha256).hexdigest()
        response.set_cookie('home_login', browser + '.' + signature, httponly=True,
                            secure=settings.secure_cookies, samesite='strict', max_age=900, path='/api/auth/login')
        return response

    @app.get('/login.js')
    def login_script():return FileResponse(STATIC/'login.js',media_type='text/javascript')

    @app.get('/credentials.js')
    def credential_script():return FileResponse(STATIC/'credentials.js',media_type='text/javascript')

    @app.get('/auth-navigation.js')
    def auth_navigation_script():return FileResponse(STATIC/'auth-navigation.js',media_type='text/javascript')

    @app.get('/favicon.svg')
    def favicon():return FileResponse(STATIC/'favicon.svg',media_type='image/svg+xml')

    @app.get('/login.css')
    def login_style():return FileResponse(STATIC/'login.css',media_type='text/css')

    @app.post('/api/auth/login')
    async def login(request:Request):
        if request.headers.get('origin')!=settings.public_origin or request.headers.get('x-dashboard-request')!='1':
            raise HTTPException(403,'Open the dashboard sign-in page.')
        address=request.client.host if request.client else 'unknown'
        browser = request.cookies.get('home_login', '')
        if len(browser) <= 128 and '.' in browser:
            identity, signature = browser.rsplit('.', 1)
            expected = hmac.new(secret, identity.encode(), hashlib.sha256).hexdigest()
            if hmac.compare_digest(signature, expected):
                address = 'browser:' + identity
        if limiter.blocked(address):raise HTTPException(429,'Too many sign-in attempts. Try again in 15 minutes.')
        # Limits cookie churn and expensive scrypt work without trusting X-Forwarded-For.
        if not login_budget.allow('global', 30):
            raise HTTPException(429, 'Sign-in is busy. Try again in one minute.')
        values=await payload(request,4096)
        if set(values)!={'password'} or not isinstance(values['password'],str) or not verify_password(values['password'],password_hash):
            limiter.record(address)
            repo.event('anonymous','auth.login_failed',status='denied')
            raise HTTPException(401,'Sign-in failed.')
        cookie=secrets.token_urlsafe(48)
        repo.session_create(token_hash(cookie),time.time()+settings.session_seconds)
        repo.event('owner','auth.login')
        response=JSONResponse({'authenticated':True})
        response.set_cookie(COOKIE,cookie,httponly=True,secure=settings.secure_cookies,samesite='strict',max_age=settings.session_seconds,path='/')
        return response

    @app.get('/api/auth/session')
    def session(request:Request):
        cookie=owner(request)
        return {'authenticated':True,'request_token':csrf_token(cookie,secret)}

    @app.post('/api/auth/logout')
    def logout(request:Request):
        cookie=owner(request,True);repo.session_remove(token_hash(cookie))
        repo.event('owner','auth.logout')
        response=JSONResponse({'authenticated':False});response.delete_cookie(COOKIE,path='/')
        return response

    @app.get('/api/state')
    def state(request:Request):
        cookie=owner(request)
        return {**runtime.state(),'demo':getattr(runtime,'demo',False),'request_token':csrf_token(cookie,secret),'command_busy':repo.busy() or runtime.action_lock.locked() is True,
                'collection':{'interval_seconds':repo.preference('read_interval',settings.poll_seconds)}}

    @app.get('/api/myuplink')
    def myuplink(request:Request):
        cookie=owner(request)
        return {**runtime.myuplink.state(),'demo':getattr(runtime,'demo',False),'request_token':csrf_token(cookie,secret),'command_busy':repo.busy() or runtime.action_lock.locked() is True}

    @app.get('/api/settings')
    def owner_settings(request:Request):
        owner(request)
        try:
            principals = policy.load()
        except (OSError, ValueError):
            raise HTTPException(503, 'Agent policy unavailable.')
        current=runtime.state();schema=catalog(current)
        result={'agents':[{'id':p['id'],'enabled':p.get('enabled',True)} for p in principals]}
        usage=repo.agent_usage();managed=policy.managed_ids()
        for p in result['agents']:
            raw=next(r for r in principals if r['id']==p['id'])
            authorizations=agent_authorizations(raw,schema)
            p.update(last_seen=usage.get(p['id']),managed=p['id'] in managed,
                     control_count=authorizations['control_count'],authorizations=authorizations)
        return result

    @app.post('/api/solarman/connect')
    async def connect_solarman(request: Request):
        owner(request, True)
        values = await payload(request, maximum=4096)
        if set(values) != {'email', 'password'}:
            raise HTTPException(400, 'Enter the email and password for your SOLARMAN Smart account.')
        try:
            await run_in_threadpool(runtime.refresh_solar, values)
        except SolarError as error:
            repo.event('owner', 'solarman.connect', SOLAR_DEVICE, 'failed')
            raise HTTPException(400, str(error)) from None
        repo.event('owner', 'solarman.connect', SOLAR_DEVICE)
        return {'saved': True}

    @app.post('/api/solarman/read')
    async def read_solarman(request: Request):
        owner(request, True)
        if await payload(request) != {}:
            raise HTTPException(400, 'Expected an empty object.')
        if not runtime.solarman.linked:
            raise HTTPException(409, 'Connect your SOLARMAN Smart account first.')
        try:
            refreshed = await run_in_threadpool(runtime.refresh_solar)
        except SolarError as error:
            raise HTTPException(409, str(error)) from None
        return {'refreshed': refreshed}

    @app.get('/api/logs')
    def collection_logs(request:Request):
        owner(request)
        return {'items':runtime.telemetry.collection_logs()}

    @app.post('/api/settings/monitoring')
    async def monitoring(request:Request):
        owner(request,True);v=await payload(request,128)
        if set(v)!={'interval_minutes'} or type(v['interval_minutes']) is not int or not 1<=v['interval_minutes']<=1440:
            raise HTTPException(400,'Read interval must be 1–1440 whole minutes.')
        seconds=v['interval_minutes']*60
        repo.set_preference('read_interval',seconds)
        if getattr(runtime,'collector',None):runtime.collector.set_interval(seconds)
        repo.event('owner','monitoring.interval')
        return {'interval_seconds':seconds}

    @app.post('/api/settings/agents')
    async def create_agent(request:Request):
        owner(request,True);v=await payload(request,65536)
        if 'schema_version' in v:
            try:configuration=compile_permissions(v,runtime.state());token=policy.configure(configuration,create=True)
            except (ValueError,PolicyError) as error:raise HTTPException(400,str(error))
            repo.event('owner','agent.created',configuration['id'])
            return {'id':configuration['id'],'token':token}
        if set(v)!={'id','devices'} or not isinstance(v['devices'],list) or not all(isinstance(d,str) for d in v['devices']):raise HTTPException(400,'Choose an agent name and devices.')
        known={n['id'] for n in runtime.state().get('graph',{}).get('nodes',[]) if n['id']!='internet'}
        if set(v['devices'])-known:raise HTTPException(400,'Unknown device scope.')
        try:token=policy.create_reader(v['id'],v['devices'])
        except (PolicyError,ValueError) as error:raise HTTPException(400,str(error))
        repo.event('owner','agent.created',v['id'])
        return {'id':v['id'],'token':token,'read':True,'actions':{}}

    @app.get('/api/settings/agents/schema')
    def agent_schema(request:Request):
        owner(request);return catalog(runtime.state())

    @app.get('/api/settings/agents/{ident}/permissions')
    def agent_permissions(request:Request,ident:str):
        owner(request)
        row=next((p for p in policy.load() if p['id']==ident),None)
        if not row or ident not in policy.managed_ids():raise HTTPException(404,'Dashboard-managed agent not found.')
        schema=editable_catalog(runtime.state(),row);rules=row.get('rules',[])
        if 'rules' not in row:
            rules=[{'device':d['id'],'action':c['action'],'field':c['field'],**{k:rule[k] for k in ('min','max','max_delta','cooldown_seconds','daily_limit')}}
                   for d in schema['devices'] for c in d['controls'] for rule in [row.get('actions',{}).get(c['action'],{})]
                   if d['id'] in rule.get('devices',[]) and c['field'] in rule.get('fields',[])]
        controls=[{'device':r['device'],'capability':c['id'],**{k:r[k] for k in ('approval_required','approval_on_exceed') if k in r},'limits':{k:r[k] for k in ('min','max','max_delta','cooldown_seconds','daily_limit')}}
                  for r in rules for d in schema['devices'] if d['id']==r['device'] for c in d['controls'] if c['action']==r['action'] and c['field']==r['field']]
        reads=row.get('read_scopes',{d:['state','history','alerts'] for d in row['devices'] if row.get('read')})
        fields=row.get('state_fields',{d['id']:[r['id'] for r in d['readings']] for d in schema['devices'] if 'state' in reads.get(d['id'],[])})
        return {'schema_version':2,'id':ident,'enabled':row.get('enabled',True),'requests_per_minute':row.get('requests_per_minute',120),
                'read_scopes':reads,'state_fields':fields,'controls':controls,'catalog':schema,
                'revision':hashlib.sha256(json.dumps(row,sort_keys=True).encode()).hexdigest()}

    @app.post('/api/settings/agents/{ident}/permissions')
    async def update_agent_permissions(request:Request,ident:str):
        owner(request,True);v=await payload(request,65536)
        if v.get('id')!=ident:raise HTTPException(400,'Agent identity cannot be renamed here.')
        try:
            with policy.lock:
                previous=next((p for p in policy.load() if p['id']==ident),None)
                revision=v.pop('revision',None)
                if previous is None:raise ValueError('Agent not found.')
                if revision!=hashlib.sha256(json.dumps(previous,sort_keys=True).encode()).hexdigest():
                    raise HTTPException(409,'Permissions changed. Reload before saving.')
                policy.configure(compile_permissions(v,runtime.state(),previous))
        except (ValueError,PolicyError) as error:raise HTTPException(400,str(error))
        repo.event('owner','agent.permissions',ident)
        updated=next(p for p in policy.load() if p['id']==ident)
        return {'saved':True,'revision':hashlib.sha256(json.dumps(updated,sort_keys=True).encode()).hexdigest()}

    @app.post('/api/settings/agents/{ident}/revoke')
    async def revoke_agent(request:Request,ident:str):
        owner(request,True)
        if await payload(request,64)!={}:raise HTTPException(400,'Expected an empty object.')
        try:policy.revoke(ident)
        except (PolicyError,ValueError) as error:raise HTTPException(400,str(error))
        repo.event('owner','agent.revoked',ident)
        return {'revoked':True}

    @app.get('/api/v1/capabilities')
    def capabilities(request:Request):
        p=agent(request)
        return {**{k:p.get(k) for k in ('id','read','devices','actions')},'requests_per_minute':p.get('requests_per_minute',120),
                'schema_version':2,'catalog':visible_catalog(p,runtime.state())}

    @app.get('/api/v1/devices')
    def agent_devices(request:Request):
        p=agent(request);return {'devices':visible_catalog(p,runtime.state())['devices']}

    @app.get('/api/v1/state')
    def agent_state(request:Request):
        p=agent(request)
        if not p.get('read'):raise HTTPException(403,'Read permission required.')
        state=runtime.state()
        schema={d['id']:d for d in catalog(state)['devices']}
        return {'generated_at':state.get('generated_at'), 'devices':[project_state(p,n,schema[n['id']])
                    for n in state.get('graph',{}).get('nodes',[]) if n['id'] in schema and can_read(p,n['id'],'state')]}

    @app.get('/api/history')
    def owner_history(request:Request,device:str,metrics:str='',hours:int=24):
        owner(request)
        selected=metrics.split(',') if metrics else []
        try:result=runtime.telemetry.graph_history(device,selected,hours)
        except ValueError:raise HTTPException(400,'Invalid history selection.')
        pump=runtime.myuplink.state()
        points={p['parameterId']:p for d in pump.get('devices',[]) for p in d.get('points',[]) if p.get('parameterId')}
        names={key:p.get('parameterName',key) for key,p in points.items()}
        from .telemetry import PUMP_METRICS
        aliases=PUMP_METRICS.get(device,{})
        for series in result['series']:
            metric=series['metric'];point=points.get(aliases.get(metric,metric),{})
            previous=series['points'][-1] if series['points'] else series.get('baseline')
            if previous and (metric=='target' or device=='heat-pump' and metric in {'43008','43009'}) and point.get('value')==previous['value']:
                series['held_until']=pump.get('checked_at')
        result['names']=names if device=='heat-pump' else {}
        return result

    @app.get('/api/v1/history')
    def history(request:Request,device:str,metric:str|None=None,limit:int=100):
        p=agent(request)
        if not can_read(p,device,'history'):raise HTTPException(403,'Device history permission required.')
        if not 1<=limit<=1000:raise HTTPException(400,'Limit must be between 1 and 1000.')
        try:items=runtime.history(device,metric,limit)
        except ValueError:raise HTTPException(400,'Invalid history query.')
        return {'items':[v for v in items if v.get('device')==device]}

    @app.get('/api/v1/alerts')
    def alerts(request:Request):
        p=agent(request)
        if not p.get('read'):raise HTTPException(403,'Read permission required.')
        return {'items':[v for v in runtime.alerts() if can_read(p,v.get('device'),'alerts')]}

    @app.get('/api/v1/reference')
    def home_reference(request:Request,document:str='installation',page:int|None=None,query:str|None=None):
        p=agent(request)
        if not any(can_read(p,d,'state') for d in ('heat-pump','pump-circuit-1','pump-circuit-2')):raise HTTPException(403,'Heating read permission required.')
        from .home_reference import reference
        try:
            result=reference(settings.data_dir,document,page,query)
            if document=='installation':
                pump=runtime.myuplink.state()
                result={**result,'current_inventory':{'checked_at':pump.get('checked_at'),
                    'equipment':[{k:d.get(k) for k in ('name','firmware','connection_state')} for d in pump.get('devices',[]) if d.get('name')=='SHK200S']},
                    'collection_interval_seconds':repo.preference('read_interval',settings.poll_seconds)}
            return result
        except ValueError:raise HTTPException(400,'Invalid reference selection.')

    @app.get('/api/v1/pump-alarms')
    def pump_alarms(request:Request):
        p=agent(request)
        if not can_read(p,'heat-pump','alerts'):raise HTTPException(403,'Pump alerts permission required.')
        return runtime.pump_state().get('pump_alarms',{'status':'unknown','items':[],'reset_available':False})

    @app.post('/api/myuplink/alarms/read',status_code=202)
    async def owner_alarm_read(request:Request):
        owner(request,True)
        if await payload(request)!={}:raise HTTPException(400,'Expected an empty object.')
        if runtime.action_lock.locked() is True or runtime.myuplink.state().get('busy') is True:
            raise HTTPException(409,'A collection or operation is running. Wait for it to finish before checking alarms.')
        record=enqueue('owner','myuplink.alarms_refresh','heat-pump',{},
                       request.headers.get('idempotency-key') or secrets.token_urlsafe(18),'Owner pump alarm check')
        return {'command_id':record['id'],'status':record['status']}

    @app.post('/api/v1/commands',status_code=202)
    async def command(request:Request):
        p=agent(request);v=await payload(request,4096)
        if set(v)!={'action','device','payload','reason'} or not isinstance(v['payload'],dict) or not isinstance(v['action'],str) or not isinstance(v['device'],str):
            raise HTTPException(400,'Expected action, device, payload and reason.')
        if v['action'] not in {'smartlife.control','myuplink.change'}:raise HTTPException(403,'Control unavailable.')
        try:rule=policy.authorize(p,v['action'],v['device'],v['payload'])
        except PolicyError as error:raise HTTPException(403,error.detail())
        if 'rules' in p:
            try:check_current_control(runtime.state(),v['device'],v['action'],v['payload'])
            except ValueError as error:raise HTTPException(403,str(error))
        queue_rule=rule
        try:return enqueue('agent:'+p['id'],v['action'],v['device'],v['payload'],request.headers.get('idempotency-key'),v['reason'],queue_rule)
        except ValueError:raise HTTPException(400,'Invalid command payload.')

    @app.get('/api/v1/commands/{ident}')
    def command_status(request:Request,ident:str):
        p=agent(request);record=approvals.record(ident)
        if not record or record['actor']!='agent:'+p['id'] or record['device'] not in p['devices']:
            raise HTTPException(404,'Command not found.')
        return command_progress(record)

    def command_progress(record):
        if record['status']=='running' and record['action']=='smartlife.control':
            progress=runtime.smartlife.state().get('progress',{})
            if isinstance(progress,dict) and progress.get('device')==record['device']:
                return {**record,'progress':{'phase':progress.get('phase','checking')}}
        return record

    @app.get('/api/approvals')
    def owner_approvals(request:Request):
        owner(request)
        return {'items':[review_record(r) for r in approvals.pending()]}

    def review_record(record):
        if not record:return record
        node=next((n for n in runtime.state().get('graph',{}).get('nodes',[]) if n['id']==record['device']),{})
        return {**record,'device_name':node.get('name',record['device'])}

    @app.post('/api/approvals/{ident}')
    async def owner_decision(request:Request,ident:str):
        owner(request,True);body=await payload(request)
        record=approvals.record(ident)
        if not record or 'approval' not in record:raise HTTPException(404,'Approval request not found.')
        reset=record['action']==RESET_ACTION
        expected_keys={'approve','reset_confirmed'} if reset and body.get('approve') is True else {'approve'}
        if set(body)!=expected_keys or type(body.get('approve')) is not bool or reset and body['approve'] and body.get('reset_confirmed') is not True:
            raise HTTPException(400,'Explicitly confirm one experimental reset attempt.' if reset else 'Choose approve or reject.')
        values=record['approval']['payload'];rule={}
        if body['approve']:
            try:
                current=next((p for p in policy.load() if 'agent:'+p['id']==record['actor'] and p.get('enabled',True)),None)
                if not current:raise PolicyError('Agent no longer active.')
                rule=policy.authorize(current,record['action'],record['device'],values,approved=True)
                check_current_control(runtime.state(),record['device'],record['action'],values)
                if reset:cached_selection(runtime.pump_state().get('pump_alarms',{}),values)
            except (OSError,ValueError):raise HTTPException(409,'This proposal no longer has a valid permission. Reject it and request a new proposal.')
            if reset and (runtime.action_lock.locked() is True or runtime.myuplink.state().get('busy') is True):
                raise HTTPException(409,'A pump read or operation is running. Wait for it to finish, then review this same request again. No reset was sent.')
        quota_rule={} if record['action']=='internet.set' and values.get('value') is False else rule
        try:start=approvals.decide(ident,body['approve'],quota_rule,override_limits=record['action'] in {'smartlife.control','myuplink.change'})
        except CommandConflict as error:raise conflict_response(error)
        repo.event('owner','approval.approved' if body['approve'] else 'approval.rejected',record['device'])
        if start:launch(approvals.record(ident),values)
        return review_record(approvals.record(ident))

    @app.get('/api/commands/{ident}')
    def owner_command_status(request:Request,ident:str):
        owner(request);record=approvals.record(ident)
        if not record:raise HTTPException(404,'Command not found.')
        return command_progress(review_record(record))

    @app.get('/api/schema')
    def schema(request:Request):
        owner(request)
        return {**app.openapi(),'x-home-api':{'version':1,'operations':[{'method':m,'path':p,'description':d} for m,p,d in OPERATIONS],
                                           'capabilities':catalog(runtime.state())}}

    @app.post('/{path:path}')
    async def owner_action(request:Request,path:str):
        owner(request,True);v=await payload(request)
        action=device=None
        exact={'api/refresh':('dashboard.refresh','dashboard'),'api/smartlife/refresh':('smartlife.refresh','smartlife'),
               'api/myuplink/read':('myuplink.refresh','heat-pump'),'api/myuplink/credentials':('myuplink.credentials','heat-pump')}
        if path in exact:action,device=exact[path]
        elif path=='api/myuplink/change':
            if type(v.get('circuit')) is not int or v['circuit'] not in (1,2):raise HTTPException(400,'Unknown circuit.')
            action,device='myuplink.change','pump-circuit-'+str(v['circuit'])
            v={k:value for k,value in v.items() if k!='circuit'}
        else:
            match=re.fullmatch(r'api/smartlife/(tuya-[0-9a-f]{16})/control',path)
            if match:action,device='smartlife.control',match[1]
        read_match=re.fullmatch(r'api/smartlife/(tuya-[0-9a-f]{16})/read',path)
        if read_match:action,device='smartlife.refresh',read_match[1]
        if action is None:raise HTTPException(404,'Action not found.')
        if action in {'dashboard.refresh','network.refresh','smartlife.refresh','myuplink.refresh','device.connect','device.test','management.open','management.close','internet.block','internet.unblock'} and v!={}:raise HTTPException(400,'Expected an empty object.')
        idem=request.headers.get('idempotency-key') or secrets.token_urlsafe(18)
        try:record=enqueue('owner',action,device,v,idem,'Owner dashboard action')
        except ValueError:raise HTTPException(400,'Invalid action payload.')
        return JSONResponse({'started':True,'saved':False,'command_id':record['id'],'status':record['status']},status_code=202)

    @app.get('/{path:path}')
    def asset(request:Request,path:str):
        name=ASSETS.get('/'+path)
        if not name:raise HTTPException(404,'Not found.')
        cookie=request.cookies.get(COOKIE,'')
        if not cookie or not repo.session_valid(token_hash(cookie)):
            if path in ('','myuplink','agent-permissions','api-docs','approvals'):
                target=request.url.path+('?' + request.url.query if request.url.query else '')
                return RedirectResponse('/login?next='+quote(target if len(target)<=2048 else '/',safe=''),status_code=303)
            raise HTTPException(401,'Sign in to the dashboard.')
        return FileResponse(STATIC/name)

    return app


class LazyApplication:
    """Uvicorn validates configuration at startup, without import-time device I/O."""
    def __init__(self):self.application=None
    async def __call__(self,scope,receive,send):
        if self.application is None:self.application=create_app()
        await self.application(scope,receive,send)


app=LazyApplication()
