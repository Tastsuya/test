import logging
import queue
import threading
import time

from ..core.events import Event, EventType
from ..core.models import LockState
from .motor import MotorTimeout, move_to_absolute

LOGGER = logging.getLogger(__name__)


class LockController:
    def __init__(self, motor, events, locked_deg, unlocked_deg, tolerance=3.0, timeout=5.0,
                 clock=time.monotonic):
        self.motor, self.events = motor, events
        self.locked_deg, self.unlocked_deg = locked_deg, unlocked_deg
        self.tolerance, self.timeout, self.clock = tolerance, timeout, clock
        self.commands = queue.Queue()
        self._state = LockState.OPEN
        self._busy = False
        self._command_lock = threading.Lock()
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name="lock", daemon=True)
        self.thread.start()

    def state(self):
        return self._state

    def busy(self):
        return self._busy or not self.commands.empty()

    def lock(self):
        with self._command_lock:
            if not self.busy() and self._state != LockState.LOCKED:
                self._busy = True
                self.commands.put(LockState.LOCKED)

    def unlock(self):
        with self._command_lock:
            if not self.busy() and self._state != LockState.OPEN:
                self._busy = True
                self.commands.put(LockState.OPEN)

    def close(self):
        self._stop.set()
        self.commands.put(None)
        self.thread.join(timeout=self.timeout + 1)
        self.motor.stop()
        self.motor.release()

    def _run(self):
        while not self._stop.is_set():
            target_state = self.commands.get()
            if target_state is None:
                break
            self._busy = True
            target = self.locked_deg if target_state == LockState.LOCKED else self.unlocked_deg
            try:
                move_to_absolute(self.motor, target, self.tolerance, self.timeout, self.clock, stop_event=self._stop)
                self._state = target_state
                self.events.put(Event(EventType.LOCK_DONE, self.clock(), {"state": self._state.value}))
            except Exception:
                LOGGER.exception("lock movement failed")
                self._state = LockState.FAULT
                self.motor.stop()
                self.events.put(Event(EventType.LOCK_DONE, self.clock(), {"state": "FAULT"}))
            finally:
                self._busy = False
