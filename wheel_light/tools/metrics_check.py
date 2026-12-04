#!/usr/bin/env python3
"""Inspect camera-only drowsiness/focus candidates and write numeric CSV metrics."""
import argparse
from contextlib import ExitStack
import csv
import logging
import math
import os
from pathlib import Path
import signal
import threading
import time

from ..core.config import load_config, make_detector_config
from ..core.vision_metrics import VisionMetrics, status_lines
from ..core.detectors import make_detectors
from ..drivers.drowsy_model import attach_prediction, prepare_model

LOGGER = logging.getLogger(__name__)


def main(argv=None):
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=str(root / "config.ini"))
    parser.add_argument("--camera", choices=("picamera2", "opencv"), default="picamera2")
    parser.add_argument("--index", type=int, default=0)
    parser.add_argument("--model", help="OpenCV LBF model path")
    parser.add_argument("--face-detector", choices=("auto", "dnn", "haar"), default="auto",
                        help="face boxes: auto prefers the local DNN model; haar is the previous backend")
    parser.add_argument("--ear-closed", type=float)
    parser.add_argument("--ear-open", type=float)
    parser.add_argument("--frames", type=int, default=0, help="0 runs until Ctrl+C")
    parser.add_argument("--interval", type=float, default=0.05)
    parser.add_argument("--print-every", type=float, default=1.0, help="seconds between console reports")
    parser.add_argument("--log-metrics", metavar="CSV", help="new CSV file; never overwrites an existing file")
    parser.add_argument("--debug-preview", action="store_true", help="show live metrics; q or Esc closes")
    parser.add_argument("--model-mode", choices=("off", "shadow", "assist"))
    args = parser.parse_args(argv)
    if args.frames < 0 or not math.isfinite(args.interval) or not 0 <= args.interval <= 0.2:
        parser.error("frames must be >= 0; interval must be between 0 and 0.2 seconds")
    if not math.isfinite(args.print_every) or args.print_every <= 0:
        parser.error("print-every must be positive and finite")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    stop = threading.Event()
    previous = signal.signal(signal.SIGTERM, lambda *_: stop.set())
    count = 0
    try:
        if args.debug_preview and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            raise RuntimeError("プレビューにはデスクトップ画面が必要です。端末だけの場合は --debug-preview を外してください。")
        config = load_config(args.config)
        if args.model_mode is not None:
            config.raw.set("drowsy_model", "mode", args.model_mode)
        _, detectors = make_detectors(config)
        monitor = VisionMetrics(make_detector_config(config), detectors=detectors)
        from ..drivers.face_analyzer import OpenCVFaceAnalyzer
        from ..drivers.camera import OpenCVCamera, Picamera2Source
        with ExitStack() as stack:
            model_worker = prepare_model(config)
            if model_worker is not None:
                stack.callback(model_worker.close)
            writer = csv_file = None
            if args.log_metrics:
                csv_path = Path(args.log_metrics).expanduser()
                csv_path.parent.mkdir(parents=True, exist_ok=True)
                csv_file = stack.enter_context(csv_path.open("x", newline="", encoding="utf-8"))
                LOGGER.info("指標CSV: %s", csv_path.resolve())
            analyzer = OpenCVFaceAnalyzer(
                model_path=args.model,
                face_detector=args.face_detector,
                ear_closed=(args.ear_closed if args.ear_closed is not None else
                            config.raw.getfloat("blink", "ear_closed", fallback=0.18)),
                ear_open=(args.ear_open if args.ear_open is not None else
                          config.raw.getfloat("blink", "ear_open", fallback=0.24)))
            stack.callback(analyzer.close)
            dimensions = dict(width=config.raw.getint("camera", "width"),
                              height=config.raw.getint("camera", "height"),
                              fps=config.raw.getint("camera", "fps"))
            camera = (Picamera2Source(**dimensions) if args.camera == "picamera2"
                      else OpenCVCamera(index=args.index, **dimensions))
            stack.callback(camera.close)
            cv = None
            if args.debug_preview:
                import cv2 as cv
                stack.callback(cv.destroyAllWindows)
            LOGGER.info("カメラ指標の確認開始。表示は判定候補です。音・モーター・LEDは動かしません。")
            LOGGER.info("pitchは下向きが正。うつぶせのPIR条件と顔の動きによる起床は対象外です。")
            last_print = None
            last_yaw_s = 0.0
            while not stop.is_set() and (args.frames == 0 or count < args.frames):
                frame = camera.read()
                obs = analyzer.analyze(frame, time.monotonic(), bgr=args.camera == "opencv")
                attach_prediction(model_worker, analyzer, obs)
                sample = monitor.update(obs)
                count += 1
                if csv_file is not None:
                    if writer is None:
                        writer = csv.DictWriter(csv_file, fieldnames=list(sample))
                        writer.writeheader()
                    writer.writerow(sample)
                    csv_file.flush()
                lines = status_lines(sample)
                yaw_reset = sample["yaw_s"] < last_yaw_s
                if yaw_reset:
                    LOGGER.info("YAW_RESET: %s / %.1fs → %.1fs / yaw=%s / frame_dt=%s",
                                sample["yaw_status"], last_yaw_s, sample["yaw_s"],
                                sample["yaw_deg"], sample["frame_dt_s"])
                if last_print is None or obs.t - last_print >= args.print_every or yaw_reset:
                    LOGGER.info(" / ".join(lines))
                    last_print = obs.t
                last_yaw_s = sample["yaw_s"]
                if cv is not None:
                    preview = (cv.cvtColor(frame, cv.COLOR_RGB2BGR) if args.camera == "picamera2"
                               else frame.copy())
                    for index, line in enumerate(lines):
                        origin = (8, 24 + index * 24)
                        cv.putText(preview, line, origin, cv.FONT_HERSHEY_SIMPLEX, .45, (0, 0, 0), 3)
                        cv.putText(preview, line, origin, cv.FONT_HERSHEY_SIMPLEX, .45, (0, 255, 0), 1)
                    cv.imshow("Wheel Light metrics - q/Esc to exit", preview)
                    if cv.waitKey(1) & 0xFF in (27, ord("q")):
                        break
                stop.wait(args.interval)
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        LOGGER.error("指標確認を停止しました: %s", exc)
        return 2
    finally:
        signal.signal(signal.SIGTERM, previous)
    LOGGER.info("指標確認終了: %dフレーム", count)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
