"""Durable, one-use owner decisions attached to exact agent commands."""
import json
import time

from .repository import CommandConflict, check_action_limits


class Approvals:
    TTL = 900

    def __init__(self, repository):
        self.repo = repository
        with self.repo.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS approvals(
                command_id TEXT PRIMARY KEY, payload TEXT NOT NULL,
                expires REAL NOT NULL, decided REAL, decision TEXT)''')
            if 'reasons' not in {r['name'] for r in db.execute('PRAGMA table_info(approvals)')}:
                db.execute("ALTER TABLE approvals ADD COLUMN reasons TEXT NOT NULL DEFAULT '[]'")
            now=time.time()
            db.execute("UPDATE commands SET status='expired',updated=? WHERE status='awaiting_approval' AND id IN (SELECT command_id FROM approvals WHERE expires<=?)",(now,now))
            db.execute('DELETE FROM approvals WHERE expires<?',(now-90*86400,))

    def create(self, actor, action, device, idem, fingerprint, reason, values, reasons=None):
        now = time.time()
        with self.repo.lock, self.repo.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT * FROM commands WHERE actor=? AND idem=?', (actor, idem)).fetchone()
            if old:
                if old['fingerprint'] != fingerprint:
                    raise CommandConflict('Idempotency key already belongs to a different request. No new request was created.','idempotency_conflict')
                return old['id']
            count = db.execute("SELECT COUNT(*) FROM commands c JOIN approvals a ON a.command_id=c.id WHERE c.actor=? AND c.status='awaiting_approval' AND a.expires>?", (actor, now)).fetchone()[0]
            if count >= 10:
                raise CommandConflict('This token already has 10 pending approval requests. Review or let them expire before adding more.','pending_approval_limit',{'used':count,'limit':10})
            import secrets
            ident = secrets.token_urlsafe(18)
            db.execute('INSERT INTO commands VALUES(?,?,?,?,?,?,?,?,?,?,NULL)',
                       (ident, actor, action, device, idem, fingerprint, reason, now, now, 'awaiting_approval'))
            db.execute('INSERT INTO approvals(command_id,payload,expires,decided,decision,reasons) VALUES(?,?,?,NULL,NULL,?)',
                       (ident, json.dumps(values, sort_keys=True, allow_nan=False), now + self.TTL,json.dumps(reasons or [],allow_nan=False)))
            field=values.get('code',values.get('field'))
            if field:db.execute('INSERT INTO command_controls VALUES(?,?)',(ident,field))
            return ident

    def details(self, ident):
        with self.repo.connect() as db:
            row = db.execute('SELECT * FROM approvals WHERE command_id=?', (ident,)).fetchone()
        return {'payload': json.loads(row['payload']), 'expires_at': row['expires'],
                'decided_at': row['decided'], 'decision': row['decision'],'reasons':json.loads(row['reasons'])} if row else None

    def record(self, ident):
        record = self.repo.command(ident)
        if not record:
            return None
        details = self.details(ident)
        if details:
            record['approval'] = details
            if record['status'] == 'awaiting_approval' and details['expires_at'] <= time.time():
                with self.repo.connect() as db:
                    db.execute("UPDATE commands SET status='expired',updated=? WHERE id=? AND status='awaiting_approval'", (time.time(), ident))
                record['status'] = 'expired'
        return record

    def pending(self):
        with self.repo.connect() as db:
            ids = [r[0] for r in db.execute("SELECT id FROM commands WHERE status='awaiting_approval' ORDER BY created DESC LIMIT 100")]
        return [record for ident in ids if (record := self.record(ident)) and record['status'] == 'awaiting_approval']

    def decide(self, ident, approve, rule, *, override_limits=False):
        now = time.time()
        with self.repo.lock, self.repo.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT c.*,a.expires FROM commands c JOIN approvals a ON a.command_id=c.id WHERE c.id=?', (ident,)).fetchone()
            if not row:
                raise ValueError('Approval request not found.')
            if row['status'] != 'awaiting_approval':
                return False
            if row['expires'] <= now:
                db.execute("UPDATE commands SET status='expired',updated=? WHERE id=?", (now, ident))
                return False
            if approve:
                if db.execute("SELECT 1 FROM commands WHERE status IN ('queued','running')").fetchone():
                    raise CommandConflict('Another action is running. Review this request again afterward. No new command was sent.','action_busy')
                if not override_limits:check_action_limits(db,row['actor'],row['action'],row['device'],rule,now)
            db.execute('UPDATE approvals SET decided=?,decision=? WHERE command_id=?', (now, 'approved' if approve else 'rejected', ident))
            db.execute('UPDATE commands SET status=?,updated=? WHERE id=?', ('queued' if approve else 'rejected', now, ident))
            return bool(approve)

    def authorized(self, ident):
        details = self.details(ident)
        return bool(details and details['decision'] == 'approved' and details['expires_at'] > time.time())
