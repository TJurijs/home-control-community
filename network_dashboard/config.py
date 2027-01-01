"""Fail-closed production configuration; no live integration starts on import."""
from dataclasses import dataclass
from pathlib import Path
import os
import stat
from urllib.parse import urlsplit


def private_file(path):
    if not path.is_absolute():
        raise ValueError('Credential and policy paths must be absolute.')
    info=path.lstat()
    if not stat.S_ISREG(info.st_mode) or path.is_symlink():
        raise ValueError('Credential and policy paths must be regular files, not symlinks.')
    if os.name!='nt' and (info.st_mode & 0o077 or info.st_uid not in (0,os.geteuid())):
        raise ValueError('Credential and policy files must have private permissions and trusted ownership.')


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    public_origin: str
    password_hash_file: Path
    session_secret_file: Path
    agent_policy_file: Path | None = None
    secure_cookies: bool = True
    local_devices: bool = False
    session_seconds: int = 365 * 86400
    allow_controls: bool = False
    poll_seconds: int = 1800
    management_enabled: bool = False

    def validate(self):
        if self.management_enabled and not self.local_devices:
            raise ValueError('Native management requires the isolated home connector.')
        if not self.data_dir.is_absolute():
            raise ValueError('HOME_DATA_DIR must be absolute.')
        for path in (self.password_hash_file,self.session_secret_file,self.agent_policy_file):
            if path is not None:private_file(path)
        parsed = urlsplit(self.public_origin)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.path or parsed.query or parsed.fragment or parsed.username:
            raise ValueError('HOME_PUBLIC_ORIGIN must be an exact HTTP(S) origin without a trailing slash.')
        if parsed.scheme != 'https' and (self.secure_cookies or parsed.hostname not in ('localhost', '127.0.0.1', 'testserver')):
            raise ValueError('Production access requires HTTPS; HTTP is only allowed for explicit loopback development.')
        if parsed.scheme=='https' and not self.secure_cookies:
            raise ValueError('HTTPS deployment requires Secure session cookies.')
        if not 300 <= self.session_seconds <= 365 * 86400:
            raise ValueError('Session lifetime outside supported range.')
        if type(self.poll_seconds) is not int or not 60<=self.poll_seconds<=86400:
            raise ValueError('HOME_POLL_SECONDS must be between 60 and 86400.')
        if not self.password_hash_file.is_file() or len(self.session_secret_file.read_bytes()) < 32:
            raise ValueError('Owner password hash and a separate session secret must be provisioned.')
        return self

    @classmethod
    def from_env(cls):
        def required(key):
            value = os.environ.get(key)
            if not value:
                raise ValueError(key + ' is required.')
            return value
        def boolean(key, default):
            v = os.environ.get(key, str(default)).lower()
            if v not in ('true', 'false'):
                raise ValueError(key + ' must be true or false.')
            return v == 'true'
        return cls(Path(required('HOME_DATA_DIR')), required('HOME_PUBLIC_ORIGIN'),
                   Path(required('HOME_ADMIN_PASSWORD_HASH_FILE')), Path(required('HOME_SESSION_SECRET_FILE')),
                   Path(os.environ['HOME_AGENT_POLICY_FILE']) if os.environ.get('HOME_AGENT_POLICY_FILE') else None,
                   boolean('HOME_SECURE_COOKIES', True), boolean('HOME_LOCAL_DEVICES', False),
                   allow_controls=boolean('HOME_ALLOW_CONTROLS', False),
                   poll_seconds=int(os.environ.get('HOME_POLL_SECONDS', '1800')),
                   management_enabled=boolean('HOME_MANAGEMENT_ENABLED', False)).validate()
