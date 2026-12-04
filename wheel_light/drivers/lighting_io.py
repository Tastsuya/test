"""Combined color/white setup matching wheel_led_production.py's setup()."""
import time


class ProductionLedIO:
    def __init__(self, gpio, data, clock, latch, white):
        self.gpio = gpio
        self.data, self.clock, self.latch, self.white = data, clock, latch, white
        self.pins = []
        self.pwm = None
        try:
            for pin in (data, clock, latch, white):
                gpio.setup(pin, gpio.OUT, initial=gpio.LOW)
                self.pins.append(pin)
            for pin in (data, clock, latch):
                gpio.output(pin, gpio.LOW)
            self.pwm = gpio.PWM(white, 1000)
            self.pwm.start(0)
            self.send_value(0)
        except BaseException:
            self.close()
            raise

    def send_value(self, value):
        self.gpio.output(self.latch, self.gpio.LOW)
        for bit in range(15, -1, -1):
            self.gpio.output(self.data, (value >> bit) & 1)
            self.gpio.output(self.clock, self.gpio.HIGH)
            time.sleep(.0005)
            self.gpio.output(self.clock, self.gpio.LOW)
        self.gpio.output(self.latch, self.gpio.HIGH)

    def close(self):
        try:
            if len(self.pins) >= 3:
                self.send_value(0)
        finally:
            try:
                if self.pwm is not None:
                    try:
                        self.pwm.ChangeDutyCycle(0)
                    finally:
                        self.pwm.stop()
                        self.pwm = None
            finally:
                try:
                    if self.white in self.pins:
                        self.gpio.output(self.white, self.gpio.LOW)
                finally:
                    if self.pins:
                        pins, self.pins = self.pins, []
                        self.gpio.cleanup(pins)
