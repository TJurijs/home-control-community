"""Durable command/session records. Interrupted commands are never replayed."""
import json
from pathlib import Path
import secrets
import sqlite3
import threading
import time
import math
from datetime import datetime, timezone
from contextlib import contextmanager, closing


class CommandConflict(ValueError):
    def __init__(self, message, code='command_conflict', details=None):
        super().__init__(message)
        self.code,self.details=code,details or {}

    def detail(self):
        return {'error':str(self),'code':self.code,'details':self.details}


def check_action_limits(db, actor, action, device, rule, now):
    extra='';params=[actor,action,device,now-86400]
    clock='c.created'
    if action=='myuplink.alarm_reset' and db.execute("SELECT 1 FROM sqlite_master WHERE name='approvals' AND type='table'").fetchone():
        # A proposal can wait 15 minutes. Reset guards start when the owner
        # admits the attempt, never when an earlier proposal was created.
        clock="COALESCE((SELECT decided FROM approvals WHERE command_id=c.id AND decision='approved'),c.created)"
    automatic_control=bool(rule.get('field') and action in {'smartlife.control','myuplink.change'})
    if automatic_control:
        extra=" AND (c.id NOT IN (SELECT command_id FROM approvals WHERE decision='approved'))" if db.execute("SELECT 1 FROM sqlite_master WHERE name='approvals' AND type='table'").fetchone() else ''
        if rule.get('field'):
            extra+=' AND (cc.field=? OR cc.field IS NULL)';params.append(rule['field'])
    rows=db.execute("SELECT "+clock+" AS created FROM commands c LEFT JOIN command_controls cc ON cc.command_id=c.id WHERE c.actor=? AND c.action=? AND c.device=? AND "+clock+">? AND c.status NOT IN ('awaiting_approval','rejected','expired')"+extra,params).fetchall()
    times=sorted(r['created'] for r in rows)
    limit=rule.get('daily_limit',1000);cooldown=max(0,rule.get('cooldown_seconds',0))
    daily=len(times)>=limit
    cooling=bool(times and times[-1]+cooldown>now)
    if not daily and not cooling:return
    ready=max(times[len(times)-limit]+86400 if daily else now,times[-1]+cooldown if cooling else now)
    retry_at=datetime.fromtimestamp(ready,timezone.utc).isoformat()
    details={'scope':'token_device_control_automatic' if automatic_control else 'token_action_device','action':action,'device':device,'used':len(times),'limit':limit,
             'window_seconds':86400,'cooldown_seconds':cooldown,'retry_at':retry_at,
             'retry_after_seconds':max(1,math.ceil(ready-now)),'cooldown_active':cooling,'daily_limit_active':daily}
    message=(f'This token has used {len(times)} of {limit} attempts for this action/device in the last 24 hours. Its daily limit is reached.' if daily else
             f'This token must wait {cooldown} seconds between attempts for this action/device. Its cooldown is active.')
    if daily and cooling:message+=' Its cooldown is also active.'
    message+=f' No new command was sent. Earliest retry: {retry_at} (if no further usage or permission changes).'
    raise CommandConflict(message,'daily_limit_reached' if daily else 'cooldown_active',details)


class Repository:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        with self.connect() as db:
            version=db.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0,1):
                raise ValueError('Operations database schema is newer than this application.')
            db.executescript('''
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY, expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS commands(
              id TEXT PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL, device TEXT NOT NULL,
              idem TEXT NOT NULL, fingerprint TEXT NOT NULL, reason TEXT NOT NULL,
              created REAL NOT NULL, updated REAL NOT NULL, status TEXT NOT NULL, result TEXT,
              UNIQUE(actor,idem));
            CREATE TABLE IF NOT EXISTS preferences(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS audit_events(id TEXT PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL,
              device TEXT NOT NULL, status TEXT NOT NULL, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS agent_usage(id TEXT PRIMARY KEY, last_seen REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS command_controls(command_id TEXT PRIMARY KEY, field TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS command_active ON commands(status) WHERE status IN ('queued','running');
            CREATE INDEX IF NOT EXISTS command_quota ON commands(action,device,created);
            CREATE INDEX IF NOT EXISTS command_created ON commands(created DESC);
            CREATE INDEX IF NOT EXISTS audit_created ON audit_events(created DESC);
            PRAGMA user_version=1;
            ''')
            db.execute("UPDATE commands SET status='uncertain', result=?, updated=? WHERE status IN ('queued','running')",
                       (json.dumps({'message': 'Service restarted during command; delivery is uncertain. No replay.'}), time.time()))
            self.compact(db)
        self.path.chmod(0o600)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def session_create(self, token_hash, expires):
        with self.connect() as db:
            db.execute('DELETE FROM sessions WHERE expires<?', (time.time(),))
            db.execute('INSERT INTO sessions VALUES(?,?)', (token_hash, expires))

    def bind_authentication(self, generation):
        """Revoke cookies after credential changes; ordinary restarts retain them."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute("SELECT value FROM preferences WHERE key='auth_generation'").fetchone()
            if old is None or json.loads(old['value']) != generation:
                db.execute('DELETE FROM sessions')
                db.execute("INSERT OR REPLACE INTO preferences VALUES('auth_generation',?)", (json.dumps(generation),))


    def preference(self,key,default=None):
        with self.connect() as db:
            row=db.execute('SELECT value FROM preferences WHERE key=?',(key,)).fetchone()
            return json.loads(row['value']) if row else default

    def set_preference(self,key,value):
        with self.connect() as db:db.execute('INSERT OR REPLACE INTO preferences VALUES(?,?)',(key,json.dumps(value)))

    def event(self,actor,action,device='',status='completed'):
        with self.connect() as db:
            db.execute('INSERT INTO audit_events VALUES(?,?,?,?,?,?)',(secrets.token_urlsafe(18),actor,action,device,status,time.time()))
            db.execute('DELETE FROM audit_events WHERE created < ?', (time.time() - 90 * 86400,))
            db.execute('DELETE FROM audit_events WHERE id IN (SELECT id FROM audit_events ORDER BY created DESC LIMIT -1 OFFSET 10000)')
            self.compact(db)

    @staticmethod
    def compact(db):
        """Retain durable idempotency/quota metadata; expire bulky old result text."""
        previous = db.execute("SELECT value FROM preferences WHERE key='last_compaction'").fetchone()
        now = time.time()
        if previous and now - float(json.loads(previous['value'])) < 86400:
            return
        db.execute("UPDATE commands SET reason='', result=NULL WHERE updated<? AND status NOT IN ('queued','running')",
                   (now - 90 * 86400,))
        db.execute('DELETE FROM audit_events WHERE created<?', (now - 90 * 86400,))
        db.execute('DELETE FROM sessions WHERE expires<?', (now,))
        db.execute("INSERT OR REPLACE INTO preferences VALUES('last_compaction',?)", (json.dumps(now),))

    def agent_seen(self,ident):
        with self.connect() as db:
            db.execute('INSERT INTO agent_usage VALUES(?,?) ON CONFLICT(id) DO UPDATE SET last_seen=excluded.last_seen WHERE agent_usage.last_seen<?',
                       (ident,time.time(),time.time()-60))

    def agent_usage(self):
        with self.connect() as db:return {r['id']:r['last_seen'] for r in db.execute('SELECT * FROM agent_usage')}

    def activity(self,limit=50):
        changes=('device.rename','device.credentials','myuplink.credentials','myuplink.change','myuplink.alarm_reset','smartlife.control','internet.block','internet.unblock','internet.set')
        with self.connect() as db:
            rows=db.execute('SELECT id,actor,action,device,status,created FROM audit_events UNION ALL SELECT id,actor,action,device,status,created FROM commands WHERE action IN ('+
                            ','.join('?' for _ in changes)+') ORDER BY created DESC LIMIT ?',(*changes,max(1,min(limit,100)))).fetchall()
            return [dict(r) for r in rows]

    def session_valid(self, token_hash):
        with self.connect() as db:
            row = db.execute('SELECT expires FROM sessions WHERE token_hash=?', (token_hash,)).fetchone()
            return bool(row and row['expires'] > time.time())

    def session_renew(self, token_hash, seconds):
        now=time.time()
        with self.lock, self.connect() as db:
            changed=db.execute('UPDATE sessions SET expires=? WHERE token_hash=? AND expires>? AND expires<?',
                               (now+seconds,token_hash,now,now+seconds/2))
            return changed.rowcount>0

    def session_remove(self, token_hash):
        with self.connect() as db:
            db.execute('DELETE FROM sessions WHERE token_hash=?', (token_hash,))

    def reserve(self, actor, action, device, idem, fingerprint, reason, rule=None):
        now = time.time()
        with self.lock, self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT * FROM commands WHERE actor=? AND idem=?', (actor, idem)).fetchone()
            if old:
                if old['fingerprint'] != fingerprint:
                    raise CommandConflict('Idempotency key already belongs to a different request. Use the original request to check its result; no new command was sent.','idempotency_conflict')
                return self.project(old), False
            if db.execute("SELECT 1 FROM commands WHERE status IN ('queued','running')").fetchone():
                raise CommandConflict('Another action is running. Wait for its result. No new command was sent.','action_busy')
            if rule:
                check_action_limits(db,actor,action,device,rule,now)
            ident = secrets.token_urlsafe(18)
            db.execute('INSERT INTO commands VALUES(?,?,?,?,?,?,?,?,?,?,NULL)',
                       (ident, actor, action, device, idem, fingerprint, reason, now, now, 'queued'))
            if rule and rule.get('field'):db.execute('INSERT INTO command_controls VALUES(?,?)',(ident,rule['field']))
            row = db.execute('SELECT * FROM commands WHERE id=?', (ident,)).fetchone()
            return self.project(row), True

    @staticmethod
    def project(row):
        result = {k: row[k] for k in ('id', 'actor', 'action', 'device', 'reason', 'created', 'updated', 'status')}
        result['result'] = json.loads(row['result']) if row['result'] else None
        return result

    def command(self, ident):
        with self.connect() as db:
            row = db.execute('SELECT * FROM commands WHERE id=?', (ident,)).fetchone()
            return self.project(row) if row else None

    def recent(self, limit=25):
        with self.connect() as db:
            rows = db.execute('SELECT * FROM commands ORDER BY created DESC LIMIT ?',
                              (max(1, min(int(limit), 100)),)).fetchall()
            return [self.project(row) for row in rows]

    def update(self, ident, status, result=None):
        with self.connect() as db:
            db.execute('UPDATE commands SET status=?,result=?,updated=? WHERE id=?',
                       (status, json.dumps(result) if result else None, time.time(), ident))

    def busy(self):
        with self.connect() as db:
            return bool(db.execute("SELECT 1 FROM commands WHERE status IN ('queued','running')").fetchone())

    def interrupt_pending(self):
        with self.connect() as db:
            db.execute("UPDATE commands SET status='uncertain',result=?,updated=? WHERE status IN ('queued','running')",
                       (json.dumps({'message':'Service stopping; delivery uncertain. No automatic retry.'}),time.time()))

def revoke_owner_sessions(path):
    """Does not instantiate Repository or reclassify live commands."""
    path = Path(path).resolve(strict=True)
    with closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=5)) as db:
        with db:
            db.execute('DELETE FROM sessions')
            db.execute('INSERT INTO audit_events VALUES(?,?,?,?,?,?)',
                       (secrets.token_urlsafe(18), 'operator', 'auth.revoke_all', '', 'completed', time.time()))
