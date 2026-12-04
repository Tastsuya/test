"""16 color LED channels via the two 74HC595s in wheel_led_production.py."""
import fcntl
from itertools import cycle
from pathlib import Path
import threading
import time

from ..core.lighting_pattern import PRODUCTION_PATTERN, rest_steps

def validate_buildhat_pins(data_pin, latch_pin):
    """Reject shared lines before the application initializes any hardware.

    Physical 11 is Build HAT CTS (GPIO17). Physical 15 is GPIO22,
    used as BOOT0 by the installed Build HAT SDK's reset procedure.
    """
    if data_pin == 11 or latch_pin == 15:
        raise ValueError(
            "カラーLEDとBuild HATのGPIOが重複します。変更後の配線に合わせて "
            "--color-data-pin 31 --color-latch-pin 33 を指定してください。"
        )


class ColorLedController:
    def __init__(self, gpio=None, lock_path=None, lock_gpio=True, data_pin=31, latch_pin=33,
                 lighting_io=None):
        # Arguments always use physical header numbering, even in BCM mode.
        if data_pin not in (11, 31) or latch_pin not in (15, 33):
            raise ValueError("color DATA pin must be physical 11/31; LATCH pin must be physical 15/33")
        # The caller can share the lease already held by WhiteLedController.
        self._lock = None
        self.pins = []
        self._pattern_stop = threading.Event()
        self._pattern_thread = None
        self._pattern_error = None
        self._lighting_io = lighting_io
        try:
            if lighting_io is not None:
                if lock_gpio:
                    raise ValueError('shared lighting IO requires the existing LED GPIO lease')
                self.gpio = lighting_io.gpio
                self.data, self.clock, self.latch = lighting_io.data, lighting_io.clock, lighting_io.latch
                self.pins = [self.data, self.clock, self.latch]
                return  # GPIO and the initial off frame were set up together with white PWM.
            if lock_gpio:
                path = lock_path or Path(__file__).resolve().parents[1] / ".wheel_led_gpio.lock"
                self._lock = Path(path).open("a")
                try:
                    fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise RuntimeError("別のLEDプログラムが実行中です。Ctrl+Cで終了してから起動してください。")
            if gpio is None:
                import RPi.GPIO as gpio
            self.gpio = gpio
            mode = gpio.getmode()
            if mode is None:
                gpio.setmode(gpio.BCM)
                mode = gpio.BCM
            pins = ((data_pin, 13, latch_pin) if mode == gpio.BOARD else
                    ({11: 17, 31: 6}[data_pin], 27, {15: 22, 33: 13}[latch_pin]))
            self.data, self.clock, self.latch = pins
            for pin in pins:
                gpio.setup(pin, gpio.OUT, initial=gpio.LOW)
                self.pins.append(pin)
            self.set_on(False)
        except BaseException:
            self.close()
            raise

    def set_on(self, on):
        self.set_value(0xFFFF if on else 0)

    def set_value(self, value):
        """Hold a register value after cancelling the current animation."""
        if type(value) is not int or not 0 <= value <= 0xFFFF:
            raise ValueError('LED value must be a 16-bit integer')
        self._stop_pattern()
        self._pattern_error = None
        self._write_value(value)

    def set_alert(self, white_led=None):
        """Run the original production sequence independently of camera timing."""
        self._start_pattern(PRODUCTION_PATTERN, 'color-led-alert', white_led)

    def set_rest(self, pair_index=0):
        """Blink one fixed pair for this break; leave the white output alone."""
        self._start_pattern(rest_steps(pair_index), 'color-led-rest')

    def _start_pattern(self, pattern, name, white_led=None):
        self._stop_pattern()
        self._pattern_error = None
        self._pattern_stop = threading.Event()
        self._write_value(0)
        steps = cycle(pattern)
        first = next(steps)
        self._apply_step(first, white_led)
        self._pattern_thread = threading.Thread(
            target=self._run_pattern, args=(steps, first.wait_s, white_led, self._pattern_stop),
            name=name, daemon=True)
        self._pattern_thread.start()

    def _apply_step(self, step, white_led):
        if step.color is not None:
            self._write_value(step.color)
        if step.white is not None and white_led is not None:
            white_led.setWhiteBrightness(step.white)

    def _run_pattern(self, steps, wait_s, white_led, stop):
        try:
            while not stop.wait(wait_s):
                step = next(steps)
                self._apply_step(step, white_led)
                wait_s = step.wait_s
        except Exception as exc:
            self._pattern_error = str(exc)
            stop.set()

    def _stop_pattern(self):
        self._pattern_stop.set()
        if self._pattern_thread is not None:
            # Each wait is interruptible, including the two-second all-on step.
            # Join before returning to steady light or cleaning up GPIO/PWM.
            self._pattern_thread.join()
            self._pattern_thread = None

    def update(self, t):
        """Report background output errors to the main session loop."""
        if self._pattern_error is not None:
            raise RuntimeError("LED点灯パターンの出力に失敗しました: %s" % self._pattern_error)

    def _write_value(self, value):
        if self._lighting_io is not None:
            self._lighting_io.send_value(value)
            return
        self.gpio.output(self.latch, self.gpio.LOW)
        for bit in range(15, -1, -1):
            self.gpio.output(self.data, (value >> bit) & 1)
            self.gpio.output(self.clock, self.gpio.HIGH)
            time.sleep(.0005)
            self.gpio.output(self.clock, self.gpio.LOW)
        self.gpio.output(self.latch, self.gpio.HIGH)

    def close(self):
        try:
            if self.pins:
                try:
                    if len(self.pins) == 3:
                        self.set_on(False)
                finally:
                    pins, self.pins = self.pins, []
                    if self._lighting_io is None:
                        self.gpio.cleanup(pins)
        finally:
            if self._lock is not None:
                self._lock.close()
                self._lock = None
