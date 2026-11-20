"""Server-wide limits shared by every job thread: video clips being generated
at the same time (admin setting, default 1) and one ffmpeg compose at a time
(phone CPU)."""

from __future__ import annotations

import threading
from contextlib import contextmanager

VIDEO_WORKERS_KEY = "video_workers"
VIDEO_WORKERS_MAX = 8


class VideoGate:
    """Server-wide cap on video clips being generated at the same time.

    ``capacity`` is read on every check, so a changed admin setting applies to
    the next clip without a restart. ``on_wait`` is called (outside the lock)
    while a caller waits, so a job can show it and notice a cancel."""

    def __init__(self, capacity):
        self._capacity = capacity
        self._cond = threading.Condition()
        self._busy = 0
        self._waiting = 0

    def state(self) -> dict:
        with self._cond:
            return {"busy": self._busy, "waiting": self._waiting, "capacity": self.capacity()}

    def capacity(self) -> int:
        try:
            return max(1, min(VIDEO_WORKERS_MAX, int(self._capacity())))
        except (TypeError, ValueError):
            return 1

    @contextmanager
    def slot(self, on_wait=None, poll: float = 5.0):
        waited = False
        with self._cond:
            self._waiting += 1
        try:
            while True:
                with self._cond:
                    if self._busy < self.capacity():
                        self._busy += 1
                        break
                    busy = self._busy
                    self._cond.wait(poll)
                    if self._busy < self.capacity():
                        continue
                if on_wait:
                    on_wait(busy, waited)  # may raise (job canceled): the slot was not taken
                waited = True
        finally:
            with self._cond:
                self._waiting -= 1
        try:
            yield waited
        finally:
            with self._cond:
                self._busy -= 1
                self._cond.notify_all()


# ffmpeg composing (final / preview) is CPU-bound: one at a time on the phone server.
COMPOSE_LOCK = threading.Lock()
