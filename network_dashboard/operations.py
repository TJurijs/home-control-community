"""Operation deadlines are independent of an HTTP caller's waiting lifetime."""
import threading
import time


class OperationExpired(ValueError):
    pass


class Operation:
    def __init__(self, seconds=110, clock=time.monotonic):
        self.clock = clock
        self.deadline = clock() + seconds
        self.cancelled = threading.Event()

    def check(self):
        remaining = self.deadline - self.clock()
        if self.cancelled.is_set() or remaining <= 0:
            raise OperationExpired('Operation expired; no further dispatch is allowed.')
        return remaining


# A timed-out worker can outlive its runtime. Retain ownership until process exit
# if orderly shutdown cannot join it, including when the runtime is collected.
_retained_locks = []


def retain_ownership(lock):
    if lock is not None and lock not in _retained_locks:
        _retained_locks.append(lock)
