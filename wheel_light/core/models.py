from dataclasses import dataclass
from enum import Enum
from typing import Optional


@dataclass
class FaceObservation:
    t: float
    detected: bool
    # None means that eye openness could not be measured.
    blink_l: Optional[float] = 0.0
    blink_r: Optional[float] = 0.0
    yaw: float = 0.0
    pitch: float = 0.0
    roll: float = 0.0
    motion: float = 0.0
    ear_l: Optional[float] = None
    ear_r: Optional[float] = None
    # False means yaw/pitch/roll are unavailable, not a frontal face.
    pose_valid: bool = True
    model_score: Optional[float] = None
    model_probabilities: Optional[tuple] = None


@dataclass
class WheelState:
    position_deg: float = 0.0
    rest_count: int = 0
    direction: int = 1
    swing_in_progress: bool = False


class LockState(Enum):
    OPEN = "OPEN"
    LOCKED = "LOCKED"
    FAULT = "FAULT"


class SystemState(Enum):
    IDLE = "IDLE"
    STARTING = "STARTING"
    ABSENT = "ABSENT"
    STUDYING = "STUDYING"
    RESTING = "RESTING"
    DROWSY = "DROWSY"


@dataclass
class DetectorConfig:
    close_threshold: float = 0.6
    open_threshold: float = 0.4
    window_s: float = 60.0
    closed_ratio_limit: float = 0.15
    yaw_limit_deg: float = 30.0
    yaw_hold_s: float = 10.0
    min_fill_s: float = 30.0
    face_lost_s: float = 10.0
    drowsy_closed_s: float = 3.0
    drowsy_max_yaw_deg: float = 30.0
    drowsy_max_pitch_deg: float = 25.0
    prone_pitch_deg: float = 30.0
    prone_hold_s: float = 10.0
    wake_open_s: float = 2.0
    wake_motion_thresh: float = 0.0
    rest_end_hold_s: float = 30.0
    rest_end_yaw_deg: float = 20.0
