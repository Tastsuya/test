from dataclasses import dataclass
from enum import Enum
from typing import Dict, Optional


class EventType(Enum):
    PIR_LEVEL = "PIR_LEVEL"
    WHEEL_DONE = "WHEEL_DONE"
    TAG_SCANNED = "TAG_SCANNED"
    LOCK_DONE = "LOCK_DONE"
    SHUTDOWN = "SHUTDOWN"


@dataclass(frozen=True)
class Event:
    type: EventType
    t: float
    data: Optional[Dict] = None
