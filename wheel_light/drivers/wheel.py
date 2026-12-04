import logging
import math
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from ..core.events import Event, EventType
from .motor import MotorTimeout

LOGGER = logging.getLogger(__name__)


@dataclass
class SwingRequest:
    cancel: threading.Event = field(default_factory=threading.Event)
    origin: Optional[float] = None


class WheelController:
    def __init__(self, motor, events, gear_ratio=1.0, tolerance=3.0, timeout=10.0,
                 alert_swing_deg=90.0, clock=time.monotonic, initial_position_deg=0.0,
                 alert_step_deg=0.0, alert_step_pause_s=1.0):
        for name, value in (("gear_ratio", gear_ratio), ("tolerance", tolerance), ("timeout", timeout)):
            if not math.isfinite(value) or value <= 0:
                raise ValueError("%s must be positive and finite" % name)
        if not math.isfinite(alert_swing_deg) or not 0 < alert_swing_deg <= 360:
            raise ValueError("alert_swing_deg must be in 0..360 degrees")
        if not math.isfinite(initial_position_deg) or not 0 <= initial_position_deg <= 360:
            raise ValueError("initial_position_deg must be in 0..360 degrees")
        if not math.isfinite(alert_step_deg) or not 0 <= alert_step_deg <= 360:
            raise ValueError("alert_step_deg must be in 0..360 degrees")
        if not math.isfinite(alert_step_pause_s) or alert_step_pause_s < 0:
            raise ValueError("alert_step_pause_s must be nonnegative and finite")
        self.motor, self.events = motor, events
        self.gear_ratio, self.tolerance, self.timeout = gear_ratio, tolerance, timeout
        self.alert_swing_deg, self.clock = alert_swing_deg, clock
        self.alert_step_deg, self.alert_step_pause_s = alert_step_deg, alert_step_pause_s
        self.commands = queue.Queue()
        self.stop_event = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self._busy = False
        self._lock = threading.RLock()
        self._closed = False
        self._error = None
        self._swing_request = None
        self._initial_position = initial_position_deg
        self._encoder_origin = self.motor.position_deg()
        self.position_deg = initial_position_deg
        self.thread = threading.Thread(target=self._run, name="wheel", daemon=True)
        self.thread.start()

    @property
    def error(self):
        return self._error

    def is_idle(self):
        return self._idle.is_set()

    def wait_until_idle(self, timeout=None):
        return self._idle.wait(timeout)

    def _enqueue(self, command, value=None):
        with self._lock:
            if self._closed or self.stop_event.is_set():
                raise RuntimeError("wheel controller is closed")
            if self.error:
                raise RuntimeError(self.error)
            self._idle.clear()
            self.commands.put((command, value))

    def rotate_gondola(self, plan):
        self._enqueue("rotate", plan)

    def move_to_position(self, target):
        if not math.isfinite(target) or not 0 <= target <= 360:
            raise ValueError("wheel movement would leave 0..360 degrees")
        self._enqueue("position", target)

    def start_swing(self):
        with self._lock:
            if self._swing_request is not None and not self._swing_request.cancel.is_set():
                return
            request = SwingRequest()
            self._enqueue("swing_start", request)
            self._swing_request = request

    def stop_and_return(self):
        with self._lock:
            request = self._swing_request
            if request is None:
                return
            # A pending start must not clear a stop that arrived before it ran.
            request.cancel.set()
            self._enqueue("swing_stop_return", request)

    def return_to_base(self):
        with self._lock:
            if self._swing_request:
                self._swing_request.cancel.set()
            self._enqueue("return")

    def release(self):
        self._enqueue("release")

    def close(self):
        if self._closed:
            return
        try:
            if not self.error and self._swing_request is not None:
                self.stop_and_return()
                if not self.wait_until_idle(self.timeout + 0.5):
                    LOGGER.error("wheel return timed out during shutdown")
        finally:
            with self._lock:
                self._closed = True
                self.stop_event.set()
                if self._swing_request:
                    self._swing_request.cancel.set()
                self.commands.put(("stop", None))
                self.motor.stop()
            self.thread.join(timeout=1)
            self.motor.release()
            close_motor = getattr(self.motor, "close", None)
            if close_motor is not None:
                close_motor()

    def _read_position(self):
        value = self._initial_position + (self.motor.position_deg() - self._encoder_origin) / self.gear_ratio
        if not math.isfinite(value):
            raise RuntimeError("invalid motor encoder position")
        self.position_deg = value
        return value

    def _move_to(self, target, cancel=None):
        if not math.isfinite(target) or not 0 <= target <= 360:
            raise ValueError("wheel movement would leave 0..360 degrees")
        position = self._read_position()
        start = position
        started = self.clock()
        with self._lock:
            if self.stop_event.is_set() or (cancel is not None and cancel.is_set()):
                return False
            if abs(target - position) > self.tolerance:
                LOGGER.info("MOTOR_MOVE: 開始=%.1f° / 目標=%.1f° / 速度=%s / 上限%.1f秒",
                            position, target, getattr(self.motor, "speed", "unknown"), self.timeout)
                self.motor.move_by((target - position) * self.gear_ratio)
        deadline = self.clock() + self.timeout
        next_report = started + 1.0
        while True:
            if self.stop_event.is_set() or (cancel is not None and cancel.is_set()):
                self.motor.stop()
                self._read_position()
                return False
            position = self._read_position()
            if abs(target - position) <= self.tolerance:
                self.motor.stop()
                # Encoder notifications can arrive after coast(). Confirm the
                # settled position before reporting a completed return.
                self.stop_event.wait(0.12)
                position = self._read_position()
                if self.stop_event.is_set() or (cancel is not None and cancel.is_set()):
                    return False
                if abs(target - position) <= self.tolerance:
                    return True
                with self._lock:
                    if self.stop_event.is_set() or (cancel is not None and cancel.is_set()):
                        return False
                    self.motor.move_by((target - position) * self.gear_ratio)
            now = self.clock()
            if now >= deadline:
                self.motor.stop()
                raise MotorTimeout(
                    "wheel movement timed out: start=%.1fdeg target=%.1fdeg "
                    "actual=%.1fdeg moved=%.1fdeg error=%.1fdeg elapsed=%.1fs"
                    % (start, target, position, position - start, target - position, now - started))
            if now >= next_report:
                LOGGER.info("MOTOR_WAIT: 目標=%.1f° / 実測=%.1f° / 移動量=%.1f° / 経過%.1f秒",
                            target, position, position - start, now - started)
                next_report = now + 1.0
            self.stop_event.wait(0.02)

    def _alert_leg(self, start, target, request):
        if self.alert_step_deg == 0:
            return self._move_to(target, request.cancel)
        planned = start
        direction = 1 if target >= start else -1
        while abs(target - planned) > 1e-6:
            planned += direction * min(self.alert_step_deg, abs(target - planned))
            if not self._move_to(planned, request.cancel):
                return False
            LOGGER.info("刻み回転: 目標=%.1f° / 実測=%.1f°", planned, self.position_deg)
            # A wake/exit request interrupts the pause as well as the movement.
            if request.cancel.wait(self.alert_step_pause_s) or self.stop_event.is_set():
                return False
        return True

    def _swing(self, request):
        if request.cancel.is_set():
            return
        position = self._read_position()
        if not -self.tolerance <= position <= 360 + self.tolerance:
            raise ValueError("wheel is outside 0..360 degrees; check reference position")
        # Small encoder/settling errors at either end do not change the nominal
        # 0..360 degree range or wrap 360 degrees back to zero.
        request.origin = min(360.0, max(0.0, position))
        if self.alert_swing_deg == 360:
            # Sweep the entire bounded range. This still works after a previous
            # alert ended at a position between the two endpoints.
            target, return_target = ((360.0, 0.0) if request.origin <= 180 else (0.0, 360.0))
        else:
            direction = 1 if request.origin + self.alert_swing_deg <= 360 else -1
            target = request.origin + direction * self.alert_swing_deg
            return_target = request.origin
            if not 0 <= target <= 360:
                raise ValueError("requested swing does not fit the current 0..360 degree range")
        LOGGER.info("往復回転開始: 基準=%.1f° / 目標=%.1f°", request.origin, target)
        leg_start = request.origin
        while not request.cancel.is_set() and not self.stop_event.is_set():
            if not self._alert_leg(leg_start, target, request):
                break
            if not self._alert_leg(target, return_target, request):
                break
            leg_start = return_target
            request.cancel.wait(0.05)

    def _run(self):
        while True:
            command, value = self.commands.get()
            if command == "stop":
                self.commands.task_done()
                break
            with self._lock:
                self._busy = True
            try:
                if self.stop_event.is_set() or self.error:
                    continue
                if command == "rotate":
                    if self._move_to(self._read_position() + value.delta_deg):
                        self.events.put(Event(EventType.WHEEL_DONE, self.clock(), {"state": value.new_state}))
                elif command == "position":
                    if self._move_to(value):
                        self.events.put(Event(EventType.WHEEL_DONE, self.clock(), {"position_deg": self.position_deg}))
                elif command == "swing_start":
                    self._swing(value)
                elif command == "swing_stop_return":
                    if value.origin is not None:
                        if not self._move_to(value.origin):
                            continue
                        LOGGER.info("警告開始位置への復帰完了: %.1f°", self.position_deg)
                    with self._lock:
                        if self._swing_request is value:
                            self._swing_request = None
                    self.events.put(Event(EventType.WHEEL_DONE, self.clock()))
                elif command == "return":
                    if self._move_to(0.0):
                        self.events.put(Event(EventType.WHEEL_DONE, self.clock()))
                elif command == "release":
                    self.motor.release()
            except Exception as exc:
                self._error = str(exc)
                LOGGER.exception("wheel command failed")
                self.motor.stop()
            finally:
                self.commands.task_done()
                with self._lock:
                    self._busy = False
                    if self.commands.empty():
                        self._idle.set()
