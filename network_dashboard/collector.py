"""Single bounded background collector; reads only, never resends commands."""
import threading
import time


class Collector:
    def __init__(self, runtime, interval=300):
        if not isinstance(interval, (int, float)) or not 60 <= interval <= 86400:
            raise ValueError('Collection interval must be between 60 and 86400 seconds')
        self.runtime = runtime
        self.interval = interval
        self.event = threading.Event()
        self.wake = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True, name='home-collector')

    def start(self):
        self.thread.start()

    def stop(self):
        self.event.set()
        self.wake.set()
        self.thread.join(timeout=5)

    def set_interval(self, seconds):
        if type(seconds) is not int or not 60<=seconds<=86400:raise ValueError('Read interval must be 1–1440 minutes.')
        self.interval=seconds;self.wake.set()

    def collect_once(self):
        jobs = []
        if self.runtime.myuplink.state().get('saved'):
            jobs.append(('myuplink', 'myuplink.refresh', 'heat-pump'))
        if self.runtime.smartlife.state().get('linked'):
            jobs.append(('smartlife', 'smartlife.refresh', 'smartlife'))
        for source, action, device in jobs:
            if self.event.is_set():
                return
            try:
                # Busy actions are skipped rather than competing with owner commands.
                if self.runtime.action_lock.locked():
                    continue
                result = self.runtime.execute_action(action, device, {})
                self.runtime.telemetry.source_result(source, result.get('status') in {'completed','verified'}, self.interval*3)
            except Exception:
                self.runtime.telemetry.source_result(source, False, self.interval*3)
        solar = getattr(self.runtime, 'solarman', None)
        if not self.event.is_set() and solar and solar.linked:
            try:
                self.runtime.refresh_solar()
            except Exception:
                # Solar source health is recorded independently of heating and Tuya.
                pass

    def _loop(self):
        while not self.event.is_set():
            try:
                self.collect_once()
            except Exception:
                # Source-health API reports individual failures. Worker survives storage errors.
                pass
            finished=time.monotonic()
            while not self.event.is_set():
                remaining=finished+self.interval-time.monotonic()
                if remaining<=0:break
                self.wake.wait(remaining);self.wake.clear()
