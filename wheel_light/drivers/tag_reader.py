import logging
import time

LOGGER = logging.getLogger(__name__)


class TagReader:
    """Adapter for pirc522's non-blocking request/anticoll API."""

    def __init__(self, reader=None):
        if reader is None:
            try:
                from pirc522 import RFID
            except ImportError as exc:
                raise RuntimeError("pirc522 is required for RFID") from exc
            reader = RFID()
        self.reader = reader
        self.previous_present = False
        self.card_present = False
        self.last_seen = None
        self._closed = False
        self._request_mode = 0x26

    def poll(self):
        # WUPA also detects a card left in the field after a previous exchange.
        error, _ = self.reader.request(req_mode=self._request_mode)
        self._request_mode = 0x52 if self._request_mode == 0x26 else 0x26
        self.card_present = not error
        if error:
            return None
        error, uid = self.reader.anticoll()
        if error:
            return None
        return [int(value) for value in uid]

    def poll_new(self, t=None, release_s=1.0):
        """Rearm only after sustained loss of card responses, not one RF error."""
        t = time.monotonic() if t is None else t
        uid = self.poll()
        if self.card_present:
            self.last_seen = t
        elif self.last_seen is not None and t - self.last_seen >= release_s:
            self.previous_present = False
        if uid is None or self.previous_present:
            return None
        self.previous_present = True
        return uid

    def run(self, events, clock=time.monotonic, interval_s=0.1, stop_event=None, release_s=1.0,
            close_on_exit=True):
        stop_event = stop_event or _NeverStop()
        try:
            while not stop_event.is_set():
                uid = self.poll_new(clock(), release_s=release_s)
                if uid is not None:
                    from ..core.events import Event, EventType
                    events.put(Event(EventType.TAG_SCANNED, clock(), {"uid": uid}))
                time.sleep(interval_s)
        finally:
            if close_on_exit:
                self.close()

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self.reader.cleanup()
        finally:
            if hasattr(self.reader, "spi"):
                self.reader.spi.close()


class _NeverStop:
    def is_set(self):
        return False
