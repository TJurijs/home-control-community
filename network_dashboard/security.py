"""Password verification, opaque session tokens, CSRF and bounded login throttling."""
import base64
import hashlib
import hmac
import secrets
import threading
import time
import math


def token_hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def hash_password(password):
    if not isinstance(password, str) or not 14 <= len(password) <= 256 or len(password.encode('utf-8')) > 1024:
        raise ValueError('Use 14–256 characters and at most 1024 UTF-8 bytes.')
    salt = secrets.token_bytes(16)
    result = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)
    return 'scrypt$16384$8$1$' + base64.b64encode(salt).decode() + '$' + base64.b64encode(result).decode()


def verify_password(password, encoded):
    try:
        algorithm, n, r, p, salt, expected = encoded.strip().split('$')
        if algorithm != 'scrypt' or (n, r, p) != ('16384', '8', '1') or len(password) > 1024:
            return False
        actual = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=16384, r=8, p=1)
        return hmac.compare_digest(actual, base64.b64decode(expected))
    except (ValueError, TypeError):
        return False


def csrf_token(cookie, secret):
    return hmac.new(secret, cookie.encode(), hashlib.sha256).hexdigest()


class LoginLimiter:
    def __init__(self):
        self.failures = {}
        self.lock = threading.Lock()

    def blocked(self, address):
        with self.lock:
            now = time.time()
            self.failures = {k: [t for t in v if t > now - 900] for k, v in self.failures.items() if any(t > now - 900 for t in v)}
            address=address if address in self.failures or len(self.failures)<1024 else 'overflow'
            return len(self.failures.get(address, [])) >= 5

    def record(self, address):
        with self.lock:
            if len(self.failures) >= 1024 and address not in self.failures:
                address = 'overflow'
            self.failures.setdefault(address, []).append(time.time())
            self.failures[address] = self.failures[address][-5:]


class MachineLimiter:
    """Per-principal fixed one-minute windows, using monotonic time and bounded state."""
    def __init__(self, clock=time.monotonic):
        self.clock=clock
        self.windows={}
        self.lock=threading.Lock()

    def allow(self, principal, limit):
        with self.lock:
            now=self.clock()
            self.windows={key:value for key,value in self.windows.items() if now-value[0]<60}
            if principal not in self.windows:
                if len(self.windows)>=1024:
                    return False
                self.windows[principal]=(now,0)
            start,count=self.windows[principal]
            if count>=limit:
                return False
            self.windows[principal]=(start,count+1)
            return True

    def rejection(self, principal, limit):
        with self.lock:
            start,count=self.windows.get(principal,(self.clock(),0))
            return {'used':count,'limit':limit,'window_seconds':60,
                    'retry_after_seconds':max(1,math.ceil(start+60-self.clock()))}
