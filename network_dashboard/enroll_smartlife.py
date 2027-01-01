"""Explicit operator-only Smart Life linking, independent of the dashboard UI.

Run ``python -m network_dashboard.enroll_smartlife begin`` on the service host,
view its private authorization.png over a trusted administrative channel, scan
with Smart Life, then run ``... check``. Check the identity of the requesting app. No device reads,
commands, scene execution or polling are performed by this enrollment utility.
"""
from __future__ import annotations

import argparse
import getpass
import io
import json
import logging
from pathlib import Path

from .smartlife import CLIENT_ID
from .storage import atomic_write, data_root, protect, unprotect, validate_backend

import os
SCHEMA = os.getenv('TUYA_SCHEMA', '')


def enroll(action, *, root=None, login_factory=None, prompt=None, qr_factory=None, output=print):
    """One bounded provider operation; dependencies injectable for offline tests."""
    if action not in {'begin', 'check'}:
        raise ValueError('Unknown enrollment action')
    validate_backend()
    folder = Path(root) if root is not None else data_root() / 'smart-life'
    logging.getLogger('tuya_sharing').disabled = True
    if login_factory is None:
        if not CLIENT_ID or not SCHEMA: raise ValueError('Set TUYA_CLIENT_ID and TUYA_SCHEMA for your authorized sharing application.')
        from tuya_sharing import LoginControl
        from .cloud_transport import BoundedSession, TUYA_LOGIN_ORIGIN
        def login_factory():
            client = LoginControl()
            client.session.close()
            client.session = BoundedSession({TUYA_LOGIN_ORIGIN})
            return client
    login = login_factory()

    try:
        def save(name, record):
            atomic_write(folder / (name + '.dpapi'), protect(json.dumps(record).encode()))

        if action == 'begin':
            user_code = (prompt or getpass.getpass)('Smart Life user code: ').strip()
            if not 1 <= len(user_code) <= 128 or any(ord(c) < 32 for c in user_code):
                raise ValueError('Invalid user code')
            reply = login.qr_code(CLIENT_ID, SCHEMA, user_code)
            if not reply.get('success'):
                output('Smart Life rejected the QR request. Check the user code.')
                return 1
            token = reply.get('result', {}).get('qrcode')
            if not isinstance(token, str) or not 1 <= len(token) <= 8192:
                raise ValueError('Invalid authorization response')
            if qr_factory is None:
                import qrcode
                qr_factory = qrcode.make
            image = qr_factory('tuyaSmart--qrLogin?token=' + token)
            png = io.BytesIO()
            image.save(png, format='PNG')
            save('pending', {'user_code': user_code, 'qrcode': token})
            path = folder / 'authorization.png'
            atomic_write(path, png.getvalue())
            output('Authorization QR saved privately at: ' + str(path))
            output('Scan it with Smart Life and approve access, then run the check command.')
            return 0

        path = folder / 'pending.dpapi'
        if path.stat().st_size > 32768:
            raise ValueError('Invalid pending authorization record')
        pending = json.loads(unprotect(path.read_bytes()))
        if not isinstance(pending, dict) or set(pending) != {'user_code', 'qrcode'}:
            raise ValueError('Invalid pending authorization record')
        ok, info = login.login_result(pending['qrcode'], CLIENT_ID, pending['user_code'])
        if not ok:
            output('Authorization is not complete. Approve the QR request in Smart Life, then check again.')
            return 2
        required = ('terminal_id', 'endpoint', 't', 'uid', 'expire_time', 'access_token', 'refresh_token')
        if not isinstance(info, dict) or any(k not in info for k in required):
            raise ValueError('Incomplete authorization result')
        from .cloud_transport import validate_tuya_origin
        validate_tuya_origin(info['endpoint'])
        record = {'user_code': pending['user_code'], 'terminal_id': info['terminal_id'],
                  'endpoint': info['endpoint'],
                  'token_info': {k: info[k] for k in ('t', 'uid', 'expire_time', 'access_token', 'refresh_token')}}
        save('account', record)
        path.unlink(missing_ok=True)
        (folder / 'authorization.png').unlink(missing_ok=True)
        output('Smart Life authorization saved in protected service storage. No device commands were sent.')
        return 0
    finally:
        session = getattr(login, "session", None)
        if session is not None:
            session.close()



def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['begin', 'check'])
    args = parser.parse_args(argv)
    # The SDK can log request URLs or session data; suppress during enrollment.
    logging.disable(logging.CRITICAL)
    try:
        from .instance_lock import DataDirectoryLock
        ownership = DataDirectoryLock(data_root())
        try:
            return enroll(args.action)
        finally:
            ownership.close()
    except Exception:
        print('Smart Life enrollment stopped. Check service storage, connectivity and authorization, then retry explicitly.')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
