"""Non-blocking, elapsed-time countdown for the four study indicators."""
import logging
import math

LOGGER = logging.getLogger(__name__)


class StudyIndicator:
    def __init__(self, leds, interval_s=15):
        if not math.isfinite(interval_s) or interval_s <= 0:
            raise ValueError("indicator interval must be positive and finite")
        self.leds = leds
        self.interval_s = interval_s
        self.started_at = None
        self.remaining = 0

    def start(self, t):
        self.started_at = t
        self.remaining = 4
        self.leds.set_remaining(4)
        LOGGER.info("INDICATOR_START: 4個点灯 / %.1f秒ごとに1個ずつ消灯", self.interval_s)

    def update(self, t):
        if self.started_at is None:
            return
        remaining = max(0, 4 - int(max(0, t - self.started_at) // self.interval_s))
        if remaining != self.remaining:
            self.leds.set_remaining(remaining)
            self.remaining = remaining
            LOGGER.info("INDICATOR_STATE: 残り%d個 / 経過%.1f秒", remaining, t - self.started_at)

    def stop(self):
        self.started_at = None
        self.remaining = 0
        self.leds.set_remaining(0)
