"""Bounded, cached SQLite commit checks in a dedicated non-secret probe table."""
import sqlite3
import threading
import time
from pathlib import Path


class PersistenceProbe:
    def __init__(self, paths, interval=15):
        self.paths = [Path(path) for path in paths]
        self.interval = interval
        self.checked = float('-inf')
        self.healthy = False
        self.lock = threading.Lock()

    def check(self):
        with self.lock:
            now = time.monotonic()
            if now - self.checked >= self.interval:
                self.healthy = False
                try:
                    for path in self.paths:
                        db = sqlite3.connect(path.resolve().as_uri() + '?mode=rw', uri=True, timeout=0.25)
                        try:
                            db.execute('BEGIN IMMEDIATE')
                            db.execute('CREATE TABLE IF NOT EXISTS readiness_probe(value INTEGER)')
                            db.execute('DELETE FROM readiness_probe')
                            db.execute('INSERT INTO readiness_probe VALUES(1)')
                            db.commit()
                            db.execute('DELETE FROM readiness_probe')
                            db.commit()
                        finally:
                            db.close()
                    self.healthy = True
                except (OSError, sqlite3.Error):
                    pass
                self.checked = now
            if not self.healthy:
                raise ValueError('Persistence write probe failed')
