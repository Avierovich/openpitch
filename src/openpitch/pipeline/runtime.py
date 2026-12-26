"""Time-box external work in the synchronous POSIX collection CLI.

A BaseException escapes providers' generic retry/fail-isolation handlers. Only
the outer operation boundary converts a deadline into an incomplete attempt.
The workflow also imposes a process limit as a last resort for native code
that cannot be interrupted by Python's signal handler.
"""
from __future__ import annotations

import signal
import time


class OperationTimeout(BaseException):
    pass


def bounded_call(deadline, limit_seconds, fn, *args, **kwargs):
    """Run one operation within both its ceiling and the remaining budget."""
    if deadline is None:
        return fn(*args, **kwargs)
    seconds = min(limit_seconds, deadline - time.monotonic())
    if seconds <= 0:
        raise OperationTimeout("collection deadline reached")
    if not hasattr(signal, "setitimer"):
        raise RuntimeError("bounded collection requires POSIX interval timers")
    if signal.getitimer(signal.ITIMER_REAL)[0]:
        raise RuntimeError("bounded collection cannot nest an active alarm")

    def expired(signum, frame):
        raise OperationTimeout("external operation exceeded time budget")

    previous = signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, seconds)
        return fn(*args, **kwargs)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
