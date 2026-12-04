"""White LED PWM on BCM18 (physical pin 12), sharing GPIO with RC522."""
import fcntl
from pathlib import Path

from .lighting_io import ProductionLedIO


class WhiteLedController:
    def __init__(self, gpio=None, lock_path=None, color_pins=None):
        if color_pins is not None and (len(color_pins) != 2 or
                                      color_pins[0] not in (11, 31) or color_pins[1] not in (15, 33)):
            raise ValueError('color_pins must specify physical DATA (11/31) and LATCH (15/33)')
        if lock_path is None:
            lock_path = Path(__file__).resolve().parents[1] / ".wheel_led_gpio.lock"
        self._lock = Path(lock_path).open("a")
        self._pwm = None
        self._pin = None
        self.color_io = None
        try:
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
            # RC522 uses BOARD numbering. Keep its mode and other pins intact.
            pin = 12 if mode == gpio.BOARD else 18
            if color_pins is not None:
                data, latch = color_pins
                clock = 13
                if mode != gpio.BOARD:
                    data, clock, latch = {11: 17, 31: 6}[data], 27, {15: 22, 33: 13}[latch]
                # Preserve the original DATA -> CLOCK -> LATCH -> WHITE -> PWM order.
                self.color_io = ProductionLedIO(gpio, data, clock, latch, pin)
                self._pin, self._pwm = pin, self.color_io.pwm
            else:
                gpio.setup(pin, gpio.OUT, initial=gpio.LOW)
                self._pin = pin
                self._pwm = gpio.PWM(pin, 1000)
                self._pwm.start(0)
        except BaseException:
            self.close()
            raise

    def setWhiteBrightness(self, brightness):
        brightness = max(0, min(255, brightness))
        self._pwm.ChangeDutyCycle(brightness / 255 * 100)

    def close(self):
        if self.color_io is not None:
            try:
                self.color_io.close()
            finally:
                self.color_io = None
                self._pwm = self._pin = None
                self._lock.close()
            return
        try:
            if self._pwm is not None:
                try:
                    self._pwm.ChangeDutyCycle(0)
                finally:
                    self._pwm.stop()
                    self._pwm = None
        finally:
            try:
                if self._pin is not None:
                    self.gpio.output(self._pin, self.gpio.LOW)
                    self.gpio.cleanup(self._pin)
                    self._pin = None
            finally:
                self._lock.close()
