import threading
import time


class LedController:
    OFF = "OFF"
    ILLUMINATION = "ILLUMINATION"
    ALERT = "ALERT"

    def __init__(self, gpio, pin, blink_hz=2.0):
        self.gpio, self.pin, self.blink_hz = gpio, pin, blink_hz
        self.mode = self.OFF
        self._stop = threading.Event()
        self._wake = threading.Event()
        self.thread = threading.Thread(target=self._run, name="led", daemon=True)
        gpio.setup_out(pin, False)
        self.thread.start()

    def set_mode(self, mode):
        if mode not in (self.OFF, self.ILLUMINATION, self.ALERT):
            raise ValueError("unknown LED mode: %s" % mode)
        self.mode = mode
        self._wake.set()

    def close(self):
        self._stop.set()
        self._wake.set()
        self.thread.join(timeout=1)
        self.gpio.write(self.pin, False)

    def _run(self):
        on = False
        while not self._stop.is_set():
            mode = self.mode
            if mode == self.ILLUMINATION:
                self.gpio.write(self.pin, True)
                self._wake.wait(0.05)
            elif mode == self.ALERT:
                on = not on
                self.gpio.write(self.pin, on)
                self._wake.wait(1.0 / max(0.1, 2 * self.blink_hz))
            else:
                self.gpio.write(self.pin, False)
                self._wake.wait(0.05)
            self._wake.clear()
