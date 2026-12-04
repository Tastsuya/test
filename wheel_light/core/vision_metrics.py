"""Shared vision measurements for camera diagnostics and system control."""
from .detectors import (DrowsyDetector, EyeStateFilter, LowFocusDetector,
                        RestEndDetector, WakeDetector)


class VisionMetrics:
    def __init__(self, config, max_gap_s=0.5, detectors=None):
        self.config = config
        self.max_gap_s = max_gap_s
        if detectors is None:
            self.eyes = EyeStateFilter(config.close_threshold, config.open_threshold)
            self.drowsy = DrowsyDetector(config)
            self.wake = WakeDetector(config.wake_open_s, config.wake_motion_thresh)
            self.focus = LowFocusDetector(config)
            self.rest_end = RestEndDetector(config.rest_end_hold_s, config.rest_end_yaw_deg)
        else:
            self.eyes = detectors["eyes"]
            self.drowsy = detectors["drowsy"]
            self.wake = detectors["wake"]
            self.focus = detectors["low_focus"]
            self.rest_end = detectors["rest_end"]
        self.focus.yaw.max_dt = max_gap_s
        self.last_t = self.started_t = None

    def update(self, obs, pir_high=True, model_score=None):
        if model_score is None:
            model_score = obs.model_score
        t = obs.t
        frame_dt = None if self.last_t is None else t - self.last_t
        gap = self.last_t is not None and (t <= self.last_t or t - self.last_t > self.max_gap_s)
        if gap:
            self.eyes.reset()
            self.drowsy.reset()
            self.wake.reset()
            self.rest_end.reset()
            if t <= self.last_t:
                self.focus.reset()
                self.started_t = t
            else:
                # The yaw timer itself excludes slow/missing intervals while
                # retaining evidence until the configured face-loss timeout.
                self.focus.window.pause(t)
        self.last_t = t
        if self.started_t is None:
            self.started_t = t
        if obs.detected:
            closed = self.eyes.update(obs.blink_l, obs.blink_r)
        else:
            self.eyes.reset()
            closed = None
        # Camera-only callers default to no prone inference; full control passes PIR.
        drowsy = self.drowsy.update(t, obs, closed, pir_high=pir_high, model_score=model_score)
        awake = self.wake.update(t, obs, closed)
        low_focus = self.focus.update(t, obs, closed)
        rest_end = self.rest_end.update(t, obs, closed)
        reasons = []
        if gap:
            reasons.append("FRAME_GAP")
        if not obs.detected:
            reasons.append("NO_FACE")
        else:
            if closed is None:
                reasons.append("EYES_UNKNOWN")
            if not obs.pose_valid:
                reasons.append("POSE_UNKNOWN")
            elif closed and (abs(obs.yaw) > self.config.drowsy_max_yaw_deg
                             or abs(obs.pitch) > self.config.drowsy_max_pitch_deg):
                reasons.append("DROWSY_POSE_REJECTED")
            if self.drowsy.rule_active:
                reasons.append("DROWSY_CLOSED")
            if self.drowsy.model_active:
                reasons.append("DROWSY_MODEL")
            if low_focus:
                if (closed is not None and self.focus.window.fill_s() >= self.config.min_fill_s
                        and self.focus.window.ratio() > self.config.closed_ratio_limit):
                    reasons.append("LOW_FOCUS_CLOSED_RATIO")
                if obs.pose_valid and self.focus.yaw.held_s >= self.config.yaw_hold_s:
                    reasons.append("LOW_FOCUS_YAW")
            if not reasons:
                reasons.append("COLLECTING" if self.focus.window.fill_s() < self.config.min_fill_s
                               else "MONITORING")
        if self.drowsy.prone_active:
            reasons.append("DROWSY_PRONE")

        def held(since):
            return 0.0 if since is None else max(0.0, t - since)

        pose_valid = obs.detected and obs.pose_valid
        return {
            "t_s": t, "elapsed_s": t - self.started_t, "frame_dt_s": frame_dt,
            "detected": int(obs.detected), "pose_valid": int(pose_valid),
            "eyes": "unknown" if closed is None else ("closed" if closed else "open"),
            "blink_l": obs.blink_l if obs.detected else None,
            "blink_r": obs.blink_r if obs.detected else None,
            "ear_l": obs.ear_l if obs.detected else None,
            "ear_r": obs.ear_r if obs.detected else None,
            "yaw_deg": obs.yaw if pose_valid else None,
            "pitch_deg": obs.pitch if pose_valid else None,
            "roll_deg": obs.roll if pose_valid else None,
            "closed_s": held(self.drowsy.closed_since),
            "open_s": held(self.wake.open_since),
            "closed_ratio": self.focus.window.ratio(),
            "valid_s": self.focus.window.fill_s(), "yaw_s": self.focus.yaw.held_s,
            "yaw_status": self.focus.yaw.status,
            "rest_end_s": held(self.rest_end.since),
            "drowsy": int(drowsy), "awake": int(awake),
            "low_focus": int(low_focus), "rest_end": int(rest_end),
            "model_score": model_score, "model_mode": self.drowsy.model_mode,
            "reason": "|".join(reasons),
        }


def status_lines(sample):
    """ASCII overlay, also usable without a display server."""
    def number(key):
        value = sample[key]
        return "unknown" if value is None else "%.1f" % value

    frame_dt = "unknown" if sample["frame_dt_s"] is None else "%.3fs" % sample["frame_dt_s"]
    ears = tuple("unknown" if sample[key] is None else "%.3f" % sample[key]
                 for key in ("ear_l", "ear_r"))

    return [
        "face=%d eyes=%s yaw=%s pitch=%s roll=%s" % (
            sample["detected"], sample["eyes"], number("yaw_deg"), number("pitch_deg"), number("roll_deg")),
        "closed=%.1fs open=%.1fs ratio=%.1f%% valid=%.1fs yaw_hold=%.1fs" % (
            sample["closed_s"], sample["open_s"], sample["closed_ratio"] * 100,
            sample["valid_s"], sample["yaw_s"]),
        "candidates: drowsy=%d awake=%d low_focus=%d rest_end=%d (%.1fs)" % (
            sample["drowsy"], sample["awake"], sample["low_focus"], sample["rest_end"], sample["rest_end_s"]),
        "yaw_status=%s frame_dt=%s" % (sample["yaw_status"], frame_dt),
        "ear_l=%s ear_r=%s" % ears,
        "model=%s mode=%s" % ("unknown" if sample.get("model_score") is None else "%.3f" % sample["model_score"],
                                   sample.get("model_mode", "off")),
        sample["reason"],
    ]
