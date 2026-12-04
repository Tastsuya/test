import time


class Clock:
    def now(self):
        return time.monotonic()


class FakeClock:
    def __init__(self, value=0.0):
        self.value = float(value)

    def now(self):
        return self.value

    def advance(self, seconds):
        self.value += float(seconds)
