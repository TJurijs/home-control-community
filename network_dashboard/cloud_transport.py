"""Bounded authenticated cloud transport, with no redirects or ambient proxies."""
from urllib.parse import urlsplit
import socket
import threading
import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPSConnection
from urllib3.connectionpool import HTTPSConnectionPool
from .operations import Operation

# This installation's verified European sharing endpoint. Additional regions
# require explicit review; do not substitute an arbitrary provider-returned URL.
TUYA_ORIGINS = frozenset({'https://apigw.tuyaeu.com'})
TUYA_LOGIN_ORIGIN = 'https://apigw.iotbing.com'


def deadline_adapter(operation):
    """Recheck after DNS/TLS and interrupt slow headers/bodies at the deadline."""
    class DeadlineConnection(HTTPSConnection):
        _deadline_timer = None

        def connect(self):
            operation.check()
            super().connect()
            try:
                remaining = operation.check()
            except Exception:
                self.close()
                raise
            self._deadline_timer = threading.Timer(remaining, self.expire)
            self._deadline_timer.daemon = True
            self._deadline_timer.start()

        def expire(self):
            operation.cancelled.set()
            connection = self.sock
            if connection is not None:
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            self.close()

        def send(self, data):
            operation.check()
            if self.sock is None:
                self.connect()
            operation.check()
            return super().send(data)

        def close(self):
            timer, self._deadline_timer = self._deadline_timer, None
            if timer is not None:
                timer.cancel()
            super().close()

    class DeadlinePool(HTTPSConnectionPool):
        ConnectionCls = DeadlineConnection

    class DeadlineAdapter(HTTPAdapter):
        def init_poolmanager(self, *args, **kwargs):
            super().init_poolmanager(*args, **kwargs)
            self.poolmanager.pool_classes_by_scheme = dict(self.poolmanager.pool_classes_by_scheme)
            self.poolmanager.pool_classes_by_scheme['https'] = DeadlinePool

    return DeadlineAdapter(max_retries=0)


def validate_tuya_origin(origin):
    if origin not in TUYA_ORIGINS:
        raise ValueError('Unapproved Smart Life region endpoint; review its exact HTTPS origin.')
    return origin


class BoundedSession(requests.Session):
    def __init__(self, origins, operation=None, maximum=2_000_000, max_requests=100, read_timeout=3):
        super().__init__()
        self.trust_env = False
        self.origins = frozenset(origins)
        self.operation = operation or Operation()
        self.mount('https://', deadline_adapter(self.operation))
        self.maximum = maximum
        self.remaining_requests = max_requests
        self.read_timeout = read_timeout

    def request(self, method, url, **kwargs):
        remaining = self.operation.check()
        parsed = urlsplit(url)
        origin = parsed.scheme + '://' + parsed.netloc
        if origin not in self.origins or parsed.username or parsed.fragment:
            raise ValueError('Unapproved cloud endpoint.')
        self.remaining_requests -= 1
        if self.remaining_requests < 0:
            raise ValueError('Cloud operation request limit exceeded.')
        kwargs.update(timeout=(min(5, remaining), min(self.read_timeout, remaining)),
                      allow_redirects=False, stream=True)
        response = super().request(method, url, **kwargs)
        try:
            if 300 <= response.status_code < 400:
                raise ValueError('Authenticated cloud redirects are prohibited.')
            chunks = []
            size = 0
            while True:
                self.operation.check()
                chunk = response.raw.read1(min(65536, self.maximum + 1 - size), decode_content=True)
                if not chunk:
                    break
                size += len(chunk)
                if size > self.maximum:
                    raise ValueError('Cloud response exceeds the size limit.')
                chunks.append(chunk)
            response._content = b''.join(chunks)
            response._content_consumed = True
            return response
        finally:
            response.close()
