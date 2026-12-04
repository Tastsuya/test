from collections import deque
from typing import Optional

from .models import DetectorConfig, FaceObservation


def make_detectors(config):
    from .config import make_detector_config
    from .lock_plan import TagFilter
    d = make_detector_config(config)
    uids = [[int(x) for x in item.split(",")] for item in config.get("lock", "tag_uids").split(";")]
    return d, {
        "eyes": EyeStateFilter(d.close_threshold, d.open_threshold),
        "drowsy": DrowsyDetector(d, config.get("drowsy_model", "mode"),
                                 config.raw.getfloat("drowsy_model", "threshold"),
                                 config.raw.getfloat("drowsy_model", "hold_s")),
        "wake": WakeDetector(d.wake_open_s, d.wake_motion_thresh),
        "low_focus": LowFocusDetector(d),
        "rest_end": RestEndDetector(d.rest_end_hold_s, d.rest_end_yaw_deg),
        "tag_filter": TagFilter(uids, config.raw.getfloat("lock", "tag_debounce_s")),
    }


class EyeStateFilter:
    def __init__(self, close_threshold=0.6, open_threshold=0.4):
        if open_threshold >= close_threshold:
            raise ValueError("open_threshold must be less than close_threshold")
        self.close_threshold = close_threshold
        self.open_threshold = open_threshold
        self.closed = False

    def update(self, blink_l, blink_r):
        if blink_l is None or blink_r is None:
            self.closed = None
            return None
        score = (blink_l + blink_r) / 2.0
        if score >= self.close_threshold:
            self.closed = True
        elif score <= self.open_threshold:
            self.closed = False
        return self.closed

    def reset(self):
        self.closed = False


class ClosedRatioWindow:
    def __init__(self, window_s=60.0, max_dt=0.5):
        self.window_s = window_s
        self.max_dt = max_dt
        self.segments = deque()
        self.valid = 0.0
        self.closed_sum = 0.0
        self.last_t = None

    def add(self, t, closed):
        dt = 0.0 if self.last_t is None else min(max(0.0, t - self.last_t), self.max_dt)
        self.last_t = t
        self.segments.append((t, dt, bool(closed)))
        self.valid += dt
        if closed:
            self.closed_sum += dt
        self._expire(t)

    def _expire(self, t):
        cutoff = t - self.window_s
        while self.segments:
            end, duration, closed = self.segments[0]
            removed = min(duration, max(0.0, cutoff - (end - duration)))
            if end <= cutoff:
                self.segments.popleft()
            elif removed:
                self.segments[0] = (end, duration - removed, closed)
            else:
                break
            self.valid -= removed
            if closed:
                self.closed_sum -= removed
            if end > cutoff:
                break
        self.valid = max(0.0, self.valid)
        self.closed_sum = max(0.0, self.closed_sum)

    def pause(self, t):
        """Keep valid history, excluding missing/unknown time from the window."""
        self.last_t = None
        self._expire(t)

    def ratio(self):
        return self.closed_sum / self.valid if self.valid else 0.0

    def fill_s(self):
        return self.valid

    def reset(self):
        self.__init__(self.window_s, self.max_dt)


class YawHoldTimer:
    def __init__(self, limit_deg=30.0, face_lost_s=10.0, max_dt=0.5):
        self.limit_deg = limit_deg
        self.face_lost_s = face_lost_s
        self.max_dt = max_dt
        self.since = None
        self.last_detected = None
        self.last_t = None
        self.held_s = 0.0
        self.status = "IDLE"

    def pause(self, t):
        """Suspend counting; expire only after face_lost_s without valid pose."""
        self.last_t = None
        expired = self.last_detected is not None and t - self.last_detected > self.face_lost_s
        if expired:
            had_hold = self.since is not None
            self.since = None
            self.held_s = 0.0
            self.status = "RESET_LOST" if had_hold else "UNKNOWN"
        else:
            self.status = "HOLD_UNKNOWN" if self.since is not None else "UNKNOWN"

    def update(self, t, obs):
        if obs.detected and obs.pose_valid:
            expired = False
            if self.last_detected is not None and t - self.last_detected > self.face_lost_s:
                expired = self.since is not None
                self.since = None
                self.last_t = None
                self.held_s = 0.0
            self.last_detected = t
            if abs(obs.yaw) >= self.limit_deg:
                self.since = t if self.since is None else self.since
                if self.last_t is not None:
                    # Slow processing must neither erase previous evidence nor
                    # turn the unobserved interval into sideways-facing time.
                    dt = t - self.last_t
                    if 0 < dt <= self.max_dt:
                        self.held_s += dt
                self.last_t = t
                self.status = "RESET_LOST" if expired else "COUNTING"
            else:
                had_hold = self.since is not None or expired
                self.since = None
                self.last_t = None
                self.held_s = 0.0
                self.status = "RESET_FRONT" if had_hold else "IDLE"
        else:
            self.pause(t)
        return self.held_s

    def reset(self):
        self.since = self.last_detected = None
        self.last_t = None
        self.held_s = 0.0
        self.status = "IDLE"


class DrowsyDetector:
    def __init__(self, config=None, model_mode="off", model_threshold=0.7, model_hold_s=3.0):
        self.config = config or DetectorConfig()
        self.model_mode = model_mode
        self.model_threshold = model_threshold
        self.model_hold_s = model_hold_s
        self.pitch_history = deque()
        self.closed_since = self.prone_since = self.model_since = None
        self.latched_down = None
        self.active = False
        self.rule_active = self.prone_active = self.model_active = False

    def update(self, t, obs, closed, pir_high, model_score=None):
        pose_ok = (obs.detected and obs.pose_valid
                   and abs(obs.yaw) <= self.config.drowsy_max_yaw_deg
                   and abs(obs.pitch) <= self.config.drowsy_max_pitch_deg)
        while self.pitch_history and t - self.pitch_history[0][0] > 1.0:
            self.pitch_history.popleft()
        if obs.detected:
            if obs.pose_valid:
                self.pitch_history.append((t, obs.pitch))
            else:
                self.pitch_history.clear()
            self.latched_down = None
            self.prone_since = None
            self.prone_active = False
            if closed and pose_ok:
                self.closed_since = t if self.closed_since is None else self.closed_since
                self.rule_active = t - self.closed_since >= self.config.drowsy_closed_s
            else:
                self.closed_since = None
                self.rule_active = False
        else:
            self.closed_since = None
            if self.latched_down is None:
                self.latched_down = max((pitch for _, pitch in self.pitch_history), default=0.0)
            if self.latched_down >= self.config.prone_pitch_deg:
                self.prone_since = t if self.prone_since is None else self.prone_since
                self.prone_active = (t - self.prone_since >= self.config.prone_hold_s) and not pir_high
            else:
                self.prone_since = None
                self.prone_active = False
            self.rule_active = False
        if (self.model_mode == "assist" and obs.detected and pose_ok
                and model_score is not None and model_score >= self.model_threshold):
            self.model_since = t if self.model_since is None else self.model_since
            self.model_active = t - self.model_since >= self.model_hold_s
        else:
            self.model_since = None
            self.model_active = False
        self.active = self.rule_active or self.prone_active or (self.model_mode == "assist" and self.model_active)
        return self.active

    def reset(self):
        self.__init__(self.config, self.model_mode, self.model_threshold, self.model_hold_s)


class WakeDetector:
    def __init__(self, open_s=2.0, motion_thresh=0.0):
        self.open_s, self.motion_thresh = open_s, motion_thresh
        self.open_since = None
        self.active = False

    def update(self, t, obs, closed):
        if obs.detected and closed is False:
            self.open_since = t if self.open_since is None else self.open_since
        else:
            self.open_since = None
        self.active = (self.open_since is not None and t - self.open_since >= self.open_s) or (
            self.motion_thresh > 0 and obs.detected and obs.motion >= self.motion_thresh)
        return self.active

    def reset(self):
        self.open_since = None
        self.active = False


class LowFocusDetector:
    def __init__(self, config):
        self.config = config
        self.window = ClosedRatioWindow(config.window_s)
        self.yaw = YawHoldTimer(config.yaw_limit_deg, config.face_lost_s)
        self.active = False

    def update(self, t, obs, closed):
        if obs.detected and closed is not None:
            self.window.add(t, closed)
        else:
            self.window.pause(t)
        yaw_held = self.yaw.update(t, obs)
        self.active = obs.detected and (
            (closed is not None and self.window.fill_s() >= self.config.min_fill_s
             and self.window.ratio() > self.config.closed_ratio_limit)
            or (obs.pose_valid and yaw_held >= self.config.yaw_hold_s))
        return self.active

    def reset(self):
        self.window.reset()
        self.yaw.reset()
        self.active = False


class RestEndDetector:
    def __init__(self, hold_s=30.0, yaw_deg=20.0):
        self.hold_s, self.yaw_deg = hold_s, yaw_deg
        self.since = None
        self.active = False

    def update(self, t, obs, closed):
        if obs.detected and obs.pose_valid and abs(obs.yaw) < self.yaw_deg and closed is False:
            self.since = t if self.since is None else self.since
            self.active = t - self.since >= self.hold_s
        else:
            self.since = None
            self.active = False
        return self.active

    def reset(self):
        self.since = None
        self.active = False
