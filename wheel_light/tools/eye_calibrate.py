#!/usr/bin/env python3
"""Measure open/closed eyes and save a separate application configuration."""
import argparse
from contextlib import ExitStack
import logging
import math
from pathlib import Path
import time

from ..core.config import load_config
from ..core.eye_calibration import estimate_ear_thresholds

LOGGER = logging.getLogger(__name__)


def collect_samples(camera, analyzer, bgr, seconds, label):
    input("正面を向き、%s状態にしてください。Enter後、準備2秒＋測定%.0f秒です: "
          % (label, seconds))
    # Keep reading during preparation so the first measured frame is current.
    ready = time.monotonic() + 2
    while time.monotonic() < ready:
        camera.read()
        time.sleep(.05)
    LOGGER.info("%sの測定開始", label)
    deadline = time.monotonic() + seconds
    samples = []
    rejected = 0
    last_print = None
    while time.monotonic() < deadline:
        frame = camera.read()
        observation = analyzer.analyze(frame, time.monotonic(), bgr=bgr)
        ears = (observation.ear_l, observation.ear_r)
        usable = (observation.detected and observation.pose_valid
                  and abs(observation.yaw) <= 20 and abs(observation.pitch) <= 25
                  and all(value is not None and math.isfinite(value) and 0 < value <= .6
                          for value in ears))
        if usable:
            samples.append(ears)
        else:
            rejected += 1
        if last_print is None or observation.t - last_print >= 1:
            LOGGER.info("%s: EAR左=%s 右=%s 有効=%d 除外=%d", label,
                        "unknown" if ears[0] is None else "%.3f" % ears[0],
                        "unknown" if ears[1] is None else "%.3f" % ears[1],
                        len(samples), rejected)
            last_print = observation.t
        time.sleep(.05)
    LOGGER.info("%sの測定終了: 有効%dフレーム / 除外%dフレーム", label, len(samples), rejected)
    return samples


def main(argv=None):
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=str(root / "config.ini"))
    parser.add_argument("--output", required=True, help="new INI file; never overwrites existing files")
    parser.add_argument("--camera", choices=("picamera2", "opencv"), default="picamera2")
    parser.add_argument("--index", type=int, default=0)
    parser.add_argument("--face-detector", choices=("auto", "dnn", "haar"), default="auto")
    parser.add_argument("--model", help="OpenCV LBF model path")
    parser.add_argument("--seconds", type=float, default=8, help="measurement time per eye state")
    args = parser.parse_args(argv)
    if not math.isfinite(args.seconds) or not 5 <= args.seconds <= 30:
        parser.error("seconds must be between 5 and 30")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        output = Path(args.output).expanduser()
        if output.exists():
            raise ValueError("出力先は既に存在します。別の名前を指定してください: %s" % output)
        config = load_config(args.config)
        # The calibration process owns only a camera and a face analyzer.
        from ..drivers.camera import OpenCVCamera, Picamera2Source
        from ..drivers.face_analyzer import OpenCVFaceAnalyzer
        with ExitStack() as stack:
            analyzer = OpenCVFaceAnalyzer(model_path=args.model, face_detector=args.face_detector)
            stack.callback(analyzer.close)
            dimensions = dict(width=config.raw.getint("camera", "width"),
                              height=config.raw.getint("camera", "height"),
                              fps=config.raw.getint("camera", "fps"))
            camera = (Picamera2Source(**dimensions) if args.camera == "picamera2"
                      else OpenCVCamera(index=args.index, **dimensions))
            stack.callback(camera.close)
            LOGGER.info("目の開閉を校正します。開眼→閉眼の順です。各測定は%.0f秒です。", args.seconds)
            opened = collect_samples(camera, analyzer, args.camera == "opencv", args.seconds, "自然に目を開いた")
            closed = collect_samples(camera, analyzer, args.camera == "opencv", args.seconds, "自然に両目を閉じた")
            ear_closed, ear_open = estimate_ear_thresholds(opened, closed)
        config.raw.set("blink", "ear_closed", "%.6f" % ear_closed)
        config.raw.set("blink", "ear_open", "%.6f" % ear_open)
        # The analyzer maps these EAR boundaries to these exact blink scores.
        config.raw.set("blink", "close_threshold", "0.6")
        config.raw.set("blink", "open_threshold", "0.4")
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("x", encoding="utf-8") as stream:
            config.raw.write(stream)
        LOGGER.info("校正完了: EAR閉眼<=%.3f / 開眼>=%.3f / 保存先: %s", ear_closed, ear_open, output.resolve())
        LOGGER.info("次回の実行時に --config %s を指定し、開眼・閉眼の両方を再確認してください。", output)
    except (KeyboardInterrupt, EOFError):
        LOGGER.info("校正を中止しました。設定は保存していません。")
        return 1
    except Exception as exc:
        LOGGER.error("校正できませんでした: %s", exc)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
