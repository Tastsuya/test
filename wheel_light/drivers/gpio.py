import logging

LOGGER = logging.getLogger(__name__)


class MockGpio:
    def __init__(self):
        self.values = {}
        self.calls = []

    def setup_out(self, pin, initial=False):
        self.calls.append(("setup_out", pin, initial))
        self.values[pin] = bool(initial)

    def setup_in(self, pin, pull_up=False):
        self.calls.append(("setup_in", pin, pull_up))

    def write(self, pin, value):
        self.calls.append(("write", pin, bool(value)))
        self.values[pin] = bool(value)

    def read(self, pin):
        return bool(self.values.get(pin, False))

    def cleanup(self):
        self.calls.append(("cleanup",))


class RealGpio:
    def __init__(self, mode="BCM"):
        try:
            import RPi.GPIO as gpio
        except ImportError as exc:
            raise RuntimeError("RPi.GPIO is required on Raspberry Pi") from exc
        self.gpio = gpio
        gpio.setmode(getattr(gpio, mode))
        self._cleaned = False

    def setup_out(self, pin, initial=False):
        self.gpio.setup(pin, self.gpio.OUT, initial=self.gpio.HIGH if initial else self.gpio.LOW)

    def setup_in(self, pin, pull_up=False):
        pud = self.gpio.PUD_UP if pull_up else self.gpio.PUD_DOWN
        self.gpio.setup(pin, self.gpio.IN, pull_up_down=pud)

    def write(self, pin, value):
        self.gpio.output(pin, self.gpio.HIGH if value else self.gpio.LOW)

    def read(self, pin):
        return bool(self.gpio.input(pin))

    def cleanup(self):
        if not self._cleaned:
            self.gpio.cleanup()
            self._cleaned = True
