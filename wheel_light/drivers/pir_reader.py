import threading
import time

from ..core.events import Event, EventType


class PirReader:
    def __init__(self, gpio, pin, events, clock=time.monotonic, interval_s=0.2):
        self.gpio, self.pin, self.events = gpio, pin, events
        self.clock, self.interval_s = clock, interval_s
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, name="pir", daemon=True)
        gpio.setup_in(pin)

    def start(self):
        self.thread.start()

    def close(self):
        self.stop_event.set()
        self.thread.join(timeout=1)

    def _run(self):
        previous = None
        while not self.stop_event.is_set():
            current = bool(self.gpio.read(self.pin))
            if current != previous:
                self.events.put(Event(EventType.PIR_LEVEL, self.clock(), {"high": current}))
                previous = current
            self.stop_event.wait(self.interval_s)
