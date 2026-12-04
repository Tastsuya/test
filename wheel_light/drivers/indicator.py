"""Four indicators on physical pins 16/18/22/32, sharing GPIO with RC522."""
import fcntl
from pathlib import Path


class IndicatorLeds:
    def __init__(self, gpio=None, lock_path=None, lock_gpio=True):
        # When lock_gpio=False the caller must hold WhiteLedController's lease.
        self._lock = None
        self.pins = []
        try:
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
            pins = (16, 18, 22, 32) if mode == gpio.BOARD else (23, 24, 25, 12)
            for pin in pins:
                gpio.setup(pin, gpio.OUT, initial=gpio.LOW)
                self.pins.append(pin)
        except BaseException:
            self.close()
            raise

    def set_remaining(self, count):
        if count not in range(5):
            raise ValueError("indicator count must be in 0..4")
        # Turn off in order: physical 16 -> 18 -> 22 -> 32.
        for index, pin in enumerate(self.pins):
            self.gpio.output(pin, self.gpio.HIGH if index >= 4 - count else self.gpio.LOW)

    def close(self):
        try:
            if self.pins:
                try:
                    self.gpio.output(self.pins, self.gpio.LOW)
                finally:
                    pins, self.pins = self.pins, []
                    self.gpio.cleanup(pins)
        finally:
            if self._lock is not None:
                self._lock.close()
                self._lock = None
