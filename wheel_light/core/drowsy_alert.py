"""Camera observation to audio alert, without requiring the other peripherals."""
from .detectors import DrowsyDetector, EyeStateFilter, WakeDetector


class DrowsyAudioAlert:
    def __init__(self, audio, config, max_gap_s=0.5, wheel=None, model_mode="off",
                 model_threshold=.7, model_hold_s=3):
        self.audio = audio
        self.wheel = wheel
        self.eyes = EyeStateFilter(config.close_threshold, config.open_threshold)
        self.drowsy = DrowsyDetector(config, model_mode, model_threshold, model_hold_s)
        self.wake = WakeDetector(config.wake_open_s, config.wake_motion_thresh)
        self.max_gap_s = max_gap_s
        self.last_t = None
        self.alerting = False
        self.closed = None
        self.reset_reason = None

    def _reset(self):
        self.eyes.reset()
        self.drowsy.reset()
        self.wake.reset()

    def update(self, observation):
        """Return 'DROWSY' or 'AWAKE' only on an alert state transition."""
        t = observation.t
        self.reset_reason = None
        if self.last_t is not None and (t <= self.last_t or t - self.last_t > self.max_gap_s):
            self._reset()
            self.reset_reason = "フレームの時刻・取得間隔が不連続"
        self.last_t = t
        if not observation.detected:
            # A missing face cannot complete a closed/open hold interval.
            self._reset()
            self.closed = None
            self.reset_reason = "顔を検出できないため継続時間をリセット"
            return None
        closed = self.eyes.update(observation.blink_l, observation.blink_r)
        self.closed = closed
        if closed is None and (self.alerting or observation.model_score is None
                               or self.drowsy.model_mode != "assist"):
            self._reset()
            self.reset_reason = "目の開閉を判定できないため継続時間をリセット"
            return None
        if not observation.pose_valid and not self.alerting:
            self.reset_reason = "顔向きを推定できないため居眠り開始を保留"
        if self.alerting:
            if self.wake.update(t, observation, closed):
                if self.wheel is not None:
                    self.wheel.stop_and_return()
                self.audio.stop()
                self.alerting = False
                self._reset()
                return "AWAKE"
        else:
            self.drowsy.update(t, observation, closed, True, model_score=observation.model_score)
            if self.drowsy.active:
                if self.wheel is not None:
                    self.wheel.start_swing()
                self.audio.play_alert()
                self.alerting = True
                self._reset()
                return "DROWSY"
        return None

    def stop(self):
        """End the current session without closing the shared wheel driver."""
        self.audio.stop()
        if self.alerting and self.wheel is not None:
            self.wheel.stop_and_return()
        self.alerting = False
        self.last_t = None
        self.closed = None
        self._reset()

    def close(self):
        try:
            self.audio.stop()
        finally:
            if self.wheel is not None:
                self.wheel.close()
            self.alerting = False
            self._reset()
