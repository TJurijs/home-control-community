"""Start a disposable demo or configure one private installation."""
import argparse
from contextlib import ExitStack
from getpass import getpass
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory

import uvicorn

from .config import Settings
from .security import hash_password
from .storage import atomic_write, private_directory, validate_backend
from .web import create_app


def initialize(root, password):
    from cryptography.fernet import Fernet
    private_directory(root)
    if any(root.iterdir()):
        raise ValueError("Choose an empty data directory. Existing data was left alone.")
    encoded = hash_password(password)
    if os.name != 'nt':
        atomic_write(root / 'storage.key', Fernet.generate_key())
    atomic_write(root / 'session.key', secrets.token_bytes(48))
    atomic_write(root / 'owner.hash', encoded.encode())


def configuration(root, origin, controls=False):
    return Settings(root, origin, root / 'owner.hash', root / 'session.key',
                    secure_cookies=origin.startswith('https://'), allow_controls=controls,
                    session_seconds=86400, poll_seconds=int(os.getenv("HOME_POLL_SECONDS", "1800")))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["demo", "init", "serve", "solar", "tuya-begin", "tuya-check"])
    command = parser.parse_args().command
    with ExitStack() as stack:
        demo = command == 'demo'
        if demo:
            root = Path(stack.enter_context(TemporaryDirectory(prefix='home-demo-')))
            initialize(root, "sample-home-only")
        else:
            root = Path(os.getenv("HOME_DATA_DIR", str(Path.home() / ".home-control"))).expanduser()
            if not root.is_absolute():
                parser.error("Use an absolute HOME_DATA_DIR.")
            if command == 'init':
                password = getpass("New owner password (14–256 characters): ")
                if not password or password != getpass("Repeat password: "):
                    parser.error("Passwords do not match.")
                try:
                    initialize(root, password)
                except ValueError as exc:
                    parser.error(str(exc))
                print("Ready. Start with python -m network_dashboard serve")
                return
            if not (root / "owner.hash").is_file():
                parser.error("First run python -m network_dashboard init")
            os.environ.setdefault("HOME_MASTER_KEY_FILE", str(root / "storage.key"))
            validate_backend()
            if command == 'solar':
                from .solarman import Solarman
                app_id = getpass("SOLARMAN app ID: ").strip()
                secret = getpass("SOLARMAN app secret: ").strip()
                if not app_id or not secret:
                    parser.error("Both fields are required.")
                Solarman(root)._save('application', {'app_id': app_id, 'app_secret': secret})
                print("Saved. Sign in under Connections in the dashboard.")
                return
            if command.startswith("tuya-"):
                from .enroll_smartlife import main as enroll
                os.environ["HOME_DATA_DIR"] = str(root)
                raise SystemExit(enroll([command.split('-')[1]]))
        origin = os.getenv("HOME_PUBLIC_ORIGIN", "http://127.0.0.1:8080")
        controls = not demo and os.getenv("HOME_ALLOW_CONTROLS", "").lower() == "true"
        settings = configuration(root, origin, controls).validate()
        runtime = None
        if demo:
            from .demo import SampleHome
            runtime = SampleHome(root)
            print("Temporary demo password: sample-home-only", flush=True)
        print("Open " + origin, flush=True)
        uvicorn.run(create_app(settings, runtime), host=os.getenv("HOME_BIND", "127.0.0.1"),
                    port=8080, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
