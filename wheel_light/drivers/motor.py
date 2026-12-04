from contextlib import contextmanager
import logging
import math
import signal
import threading
import time

LOGGER = logging.getLogger(__name__)


@contextmanager
def initialization_deadline(seconds, stage):
    """Bound the SDK's unbounded startup waits on the Pi's main thread."""
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("motor initialization must run on the main thread")
    previous_handler = signal.getsignal(signal.SIGALRM)
    previous_timer = signal.getitimer(signal.ITIMER_REAL)
    if previous_timer != (0.0, 0.0):
        raise RuntimeError("motor initialization cannot replace an active alarm timer")

    def expired(*_):
        raise MotorTimeout("モーター初期化が%.1f秒でタイムアウトしました: %s" % (seconds, stage[0]))

    signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, seconds)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_handler)


class MotorTimeout(RuntimeError):
    pass


def read_input_voltage(interface, timeout_s=2.0):
    """Read a fresh VIN response, with a deadline and no notification race.

    The installed Hat.get_vin() sends before locking and waits indefinitely.
    Use the same serial command under its response condition instead.
    """
    if not math.isfinite(timeout_s) or timeout_s <= 0:
        raise ValueError("voltage read timeout must be positive and finite")
    with interface.vincond:
        interface.vin = None
        interface.write(b"vin\r")
        if not interface.vincond.wait_for(lambda: interface.vin is not None, timeout_s):
            raise RuntimeError("Build HATの入力電圧応答が%.1f秒以内に返りませんでした。" % timeout_s)
        voltage = float(interface.vin)
    if not math.isfinite(voltage) or voltage < 0:
        raise RuntimeError("Build HATの入力電圧応答が不正です。")
    return voltage


class LegoMotorDriver:
    def __init__(self, port, speed, init_timeout_s=30.0, power_limit=None):
        if not math.isfinite(speed) or not 0 < speed <= 100:
            raise ValueError("motor speed must be in 0..100")
        if not math.isfinite(init_timeout_s) or init_timeout_s <= 0:
            raise ValueError("motor initialization timeout must be positive and finite")
        if power_limit is not None and (not math.isfinite(power_limit) or not 0 <= power_limit <= 1):
            raise ValueError("motor power limit must be finite and in 0..1")
        self.motor = None
        self.speed = speed
        self._feedback_lock = threading.Lock()
        stage = ["buildhat読み込み"]
        with initialization_deadline(init_timeout_s, stage):
            try:
                LOGGER.info("MOTOR_INIT: buildhat読み込み / ポート%s / 上限%.1f秒", port, init_timeout_s)
                try:
                    from buildhat import Motor
                except ImportError as exc:
                    raise RuntimeError("buildhat is required for motor control") from exc
                stage[0] = "Build HAT接続・ポート%sの認識待ち" % port
                LOGGER.info("MOTOR_INIT: %s（初回はファームウェアの起動待ちを含みます）", stage[0])
                self.motor = Motor(port)
                LOGGER.info("MOTOR_INIT: ポート%sの認識完了", port)
                self.motor.set_default_speed(speed)
                if power_limit is not None:
                    self.motor.plimit(power_limit)
                    LOGGER.info("MOTOR_INIT: ポート%s / 出力上限%.0f%%", port, power_limit * 100)
                stage[0] = "ポート%sの初回エンコーダー応答待ち" % port
                LOGGER.info("MOTOR_INIT: %s", stage[0])
                # This installed SDK sends selonce before acquiring portcond in
                # get(). Acquire its reentrant condition first so a fast reply
                # cannot notify before get() begins waiting. Condition.wait()
                # releases all recursion levels while the reader supplies data.
                condition = self.motor._hat.portcond[self.motor.port]
                with condition:
                    data = self.motor.get()
                self._position = float(data[1])
                self._absolute = float(data[2]) if len(data) > 2 else None
                if not math.isfinite(self._position) or (self._absolute is not None and not math.isfinite(self._absolute)):
                    raise RuntimeError("invalid initial motor encoder position")
                self.motor.when_rotated = self._on_rotated
                LOGGER.info("MOTOR_INIT: 完了 / ポート%s / 相対角度%.1f° / 絶対角度%s", port, self._position,
                            "なし" if self._absolute is None else "%.1f°" % self._absolute)
            except BaseException:
                if self.motor is not None:
                    self.close()
                raise

    def _on_rotated(self, speed, position, absolute):
        with self._feedback_lock:
            self._position = float(position)
            self._absolute = None if absolute is None else float(absolute)

    def position_deg(self):
        if self.motor is None or not self.motor.connected:
            raise RuntimeError("motor disconnected")
        with self._feedback_lock:
            return self._position

    def absolute_deg(self):
        if self.motor is None or not self.motor.connected:
            raise RuntimeError("motor disconnected")
        with self._feedback_lock:
            if self._absolute is None:
                raise RuntimeError("motor has no absolute encoder")
            return self._absolute

    def input_voltage(self):
        """Read the external motor supply without commanding movement."""
        if self.motor is None or not self.motor.connected:
            raise RuntimeError("motor disconnected")
        return read_input_voltage(self.motor._hat)

    def move_by(self, degrees, speed=None):
        if not math.isfinite(degrees):
            raise ValueError("motor movement must be finite")
        speed = self.speed if speed is None else speed
        if not math.isfinite(speed) or not 0 < speed <= 100:
            raise ValueError("motor speed must be in 0..100")
        if degrees == 0:
            return
        start = self.position_deg() / 360.0
        target = start + degrees / 360.0
        duration = abs((target - start) / (speed * 0.05))
        # Use the positional-ramp command from the installed buildhat Motor
        # implementation. Its blocking=False API spawns a helper which can send
        # a late coast() into the next move, or start after stop(). Sending the
        # same command synchronously lets the wheel worker own cancellation.
        self.motor._write(
            "port %d; combi 0 %s ; select 0 ; pid %d 0 1 s4 0.0027777778 0 5 0 .1 3 ; "
            "set ramp %.9f %.9f %.9f 0\r" %
            (self.motor.port, self.motor._combi, self.motor.port, start, target, duration))

    def move_correction(self, degrees):
        """Use a slower ramp for a small final positioning correction."""
        self.move_by(degrees, speed=min(self.speed, 5.0))

    def stop(self):
        if self.motor is not None:
            self.motor.stop()

    def release(self):
        if self.motor is not None:
            self.motor.coast()

    def close(self):
        motor = self.motor
        if motor is None:
            return
        try:
            motor.stop()
            motor.callback(None)
        finally:
            # Destroy the SDK device before its global serial shutdown, and
            # break the motor -> feedback callback -> driver reference cycle.
            self.motor = None


def shortest_angle_delta(target, current):
    return (target - current + 180.0) % 360.0 - 180.0


def move_to_absolute(driver, target, tolerance, timeout, clock=time.monotonic, stop_event=None):
    current = driver.absolute_deg()
    if not all(math.isfinite(value) for value in (target, current, tolerance, timeout)) or tolerance <= 0 or timeout <= 0:
        raise ValueError("invalid absolute motor target, feedback, tolerance or timeout")
    if stop_event is not None and stop_event.is_set():
        driver.stop()
        raise InterruptedError("motor movement cancelled")
    delta = shortest_angle_delta(target, current)
    if abs(delta) <= tolerance:
        return
    start = previous = current
    moved = 0.0
    started = clock()
    deadline = started + timeout
    next_report = started + 1.0
    last_motion = started
    command_moved = False
    command_error = delta
    corrections = 0

    def read_position(now):
        nonlocal previous, moved, last_motion, command_moved
        value = driver.absolute_deg()
        if not math.isfinite(value):
            driver.stop()
            raise RuntimeError("invalid absolute motor encoder feedback")
        step = shortest_angle_delta(value, previous)
        moved += step
        previous = value
        if abs(step) >= .5:
            last_motion = now
            command_moved = True
        return value

    def check_cancelled():
        if stop_event is not None and stop_event.is_set():
            driver.stop()
            raise InterruptedError("motor movement cancelled")

    def wait(seconds):
        if stop_event is None:
            time.sleep(seconds)
        else:
            stop_event.wait(seconds)
        check_cancelled()

    LOGGER.info("LOCK_MOTOR_MOVE: 開始=%.1f° / 目標=%.1f° / 指示回転量=%+.1f° / 上限%.1f秒",
                start, target, delta, timeout)
    driver.move_by(delta)
    while True:
        now = clock()
        current = read_position(now)
        check_cancelled()
        error = shortest_angle_delta(target, current)
        crossed = error * command_error < 0
        stalled_near = command_moved and now - last_motion >= .25
        if now < deadline and (abs(error) <= tolerance or (
                corrections < 3 and abs(error) <= 15 and (crossed or stalled_near))):
            driver.stop()
            # Confirm the settled angle: a sample inside the tolerance may be
            # followed by another encoder notification after coast().
            wait(min(.15, max(0, deadline - now)))
            now = clock()
            current = read_position(now)
            error = shortest_angle_delta(target, current)
            if now < deadline and abs(error) <= tolerance:
                break
            if now < deadline and corrections < 3 and abs(error) <= 15:
                check_cancelled()
                corrections += 1
                LOGGER.info("LOCK_MOTOR_CORRECT: %d/3 / 目標=%.1f° / 停止後実測=%.1f° / 補正=%+.1f°",
                            corrections, target, current, error)
                correction = getattr(driver, "move_correction", None)
                if correction is None:
                    driver.move_by(error)
                else:
                    correction(error)
                command_error = error
                command_moved = False
                last_motion = now
        if now >= deadline:
            driver.stop()
            if abs(moved) < 1:
                LOGGER.error("移動量がほぼ0°です。Build HATの外部駆動電源・モーター接続・機械的な拘束・エンコーダー更新を確認してください。")
            raise MotorTimeout("absolute motor movement timed out: start=%.1fdeg target=%.1fdeg "
                               "actual=%.1fdeg moved=%.1fdeg error=%.1fdeg elapsed=%.1fs corrections=%d"
                               % (start, target, current, moved, error, now - started, corrections))
        if now >= next_report:
            LOGGER.info("LOCK_MOTOR_WAIT: 目標=%.1f° / 実測=%.1f° / 移動量=%+.1f° / 経過%.1f秒",
                        target, current, moved, now - started)
            next_report = now + 1.0
        wait(.02)
    LOGGER.info("LOCK_MOTOR_DONE: 目標=%.1f° / 実測=%.1f° / 移動量=%+.1f°", target, current, moved)
