import configparser
import math
from dataclasses import dataclass
from pathlib import Path

from .models import DetectorConfig


class ConfigError(ValueError):
    pass


@dataclass
class AppConfig:
    raw: configparser.ConfigParser
    path: Path

    def get(self, section, key, fallback=None):
        return self.raw.get(section, key, fallback=fallback)


def make_detector_config(config):
    """Use the same thresholds for full control and camera diagnostics."""
    keys = {
        "close_threshold": ("blink", "close_threshold"),
        "open_threshold": ("blink", "open_threshold"),
        "window_s": ("focus", "window_s"),
        "closed_ratio_limit": ("focus", "closed_ratio_limit"),
        "yaw_limit_deg": ("focus", "yaw_limit_deg"),
        "yaw_hold_s": ("focus", "yaw_hold_s"),
        "min_fill_s": ("focus", "min_fill_s"),
        "face_lost_s": ("focus", "face_lost_s"),
        "drowsy_closed_s": ("drowsy", "closed_s"),
        "drowsy_max_yaw_deg": ("drowsy", "max_yaw_deg"),
        "drowsy_max_pitch_deg": ("drowsy", "max_pitch_deg"),
        "prone_pitch_deg": ("prone", "pitch_deg"),
        "prone_hold_s": ("prone", "hold_s"),
        "wake_open_s": ("wake", "open_s"),
        "wake_motion_thresh": ("wake", "motion_thresh"),
        "rest_end_hold_s": ("rest", "end_hold_s"),
        "rest_end_yaw_deg": ("rest", "end_yaw_deg"),
    }
    return DetectorConfig(**{name: config.raw.getfloat(*key) for name, key in keys.items()})


def load_config(path):
    parser = configparser.ConfigParser()
    if not parser.read(path):
        raise ConfigError("config file not found: %s" % path)
    required = [("pins", "pir"), ("pins", "led"), ("wheel", "gondolas"), ("lock", "tag_uids"),
                ("drowsy_model", "mode")]
    for section, key in required:
        if not parser.has_option(section, key):
            raise ConfigError("missing key %s.%s" % (section, key))
    try:
        if parser.getint("wheel", "gondolas") != 8:
            raise ConfigError("wheel.gondolas must be 8")
        close = parser.getfloat("blink", "close_threshold")
        open_ = parser.getfloat("blink", "open_threshold")
        if not 0 <= open_ < close <= 1:
            raise ConfigError("blink thresholds must satisfy 0 <= open < close <= 1")
        if parser.get("drowsy_model", "mode") not in ("off", "shadow", "assist"):
            raise ConfigError("drowsy_model.mode must be off, shadow, or assist")
        for key, lower, upper in (("threshold", 0, 1), ("hold_s", .01, 3600), ("fps", .1, 30)):
            value = parser.getfloat("drowsy_model", key)
            if not math.isfinite(value) or not lower <= value <= upper:
                raise ConfigError("drowsy_model.%s must be in %s..%s" % (key, lower, upper))
        for key, lower, upper in (("input_px", 32, 512), ("min_per_class", 2, 100000), ("train_threads", 1, 4)):
            if not lower <= parser.getint("drowsy_model", key) <= upper:
                raise ConfigError("drowsy_model.%s must be in %d..%d" % (key, lower, upper))
        parser.getboolean("drowsy_model", "auto_train")
        if not parser.get("drowsy_model", "photo_dir").strip():
            raise ConfigError("drowsy_model.photo_dir must not be empty")
        for section, key in (("wheel", "gear_ratio"), ("wheel", "speed"), ("wheel", "position_tol_deg"),
                             ("wheel", "move_timeout_s"), ("presence", "absence_timeout_s")):
            if parser.getfloat(section, key) <= 0:
                raise ConfigError("%s.%s must be positive" % (section, key))
        for section, key in (("wheel", "motor_port"), ("lock", "motor_port")):
            if parser.get(section, key).upper() not in "ABCD":
                raise ConfigError("%s.%s must be A-D" % (section, key))
        pins = [parser.getint("pins", "pir"), parser.getint("pins", "led"), parser.getint("rfid", "rst_pin")]
        if len(pins) != len(set(pins)):
            raise ConfigError("pins must not overlap")
        if not parser.get("lock", "tag_uids").strip():
            raise ConfigError("lock.tag_uids must not be empty")
    except (configparser.Error, ValueError) as exc:
        if isinstance(exc, ConfigError):
            raise
        raise ConfigError("invalid configuration: %s" % exc)
    return AppConfig(parser, Path(path))
