#!/usr/bin/env python3
"""Check face detection without starting the wheel-light controller."""
import argparse
from contextlib import ExitStack
import logging
import sys
import time
from pathlib import Path

from ..core.detectors import EyeStateFilter


def main():
    parser = argparse.ArgumentParser(description="Check camera and face/eye detection only")
    parser.add_argument("--model", default=None, help="path to lbfmodel.yaml (opencv) or face_landmarker.task (mediapipe)")
    parser.add_argument("--camera", choices=("picamera2", "opencv"), default="picamera2")
    parser.add_argument("--detector", choices=("opencv", "mediapipe"), default="opencv",
                        help="opencv uses eyelid landmarks; mediapipe requires a compatible native wheel")
    parser.add_argument("--face-detector", choices=("auto", "dnn", "haar"), default="auto",
                        help="OpenCV face boxes: auto prefers the local DNN model")
    parser.add_argument("--ear-closed", type=float, default=0.18, help="OpenCV closed-eye EAR threshold (default 0.18)")
    parser.add_argument("--ear-open", type=float, default=0.24, help="OpenCV open-eye EAR threshold (default 0.24)")
    parser.add_argument("--index", type=int, default=0, help="OpenCV camera index")
    parser.add_argument("--frames", type=int, default=100)
    parser.add_argument("--interval", type=float, default=0.1)
    parser.add_argument("--details", action="store_true",
                        help="print face angles and blink scores instead of sleep state")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    root = Path(__file__).resolve().parents[1]
    model = Path(args.model) if args.model else root / "assets" / "models" / "face_landmarker.task"
    if not args.model and not model.is_file():
        model = root.parent / "assets/models/face_landmarker.task"
    if args.detector == "mediapipe" and not model.is_file():
        print("ERROR: face model not found: %s" % model, file=sys.stderr)
        print("Place face_landmarker.task in assets/models or pass --model.", file=sys.stderr)
        return 2
    resources = ExitStack()
    try:
        from ..drivers.face_analyzer import FaceAnalyzer, OpenCVFaceAnalyzer
        analyzer = (FaceAnalyzer(str(model)) if args.detector == "mediapipe"
                    else OpenCVFaceAnalyzer(model_path=args.model, ear_closed=args.ear_closed, ear_open=args.ear_open,
                                            face_detector=args.face_detector))
        resources.callback(analyzer.close)
        if args.camera == "picamera2":
            from ..drivers.camera import Picamera2Source
            camera = Picamera2Source()
            bgr = False
        else:
            from ..drivers.camera import OpenCVCamera
            camera = OpenCVCamera(index=args.index)
            bgr = True
        resources.callback(camera.close)
        if args.detector == "opencv":
            logging.info("まぶたの開きで判定: EAR閉眼<=%.3f / 開眼>=%.3f", args.ear_closed, args.ear_open)
    except Exception as exc:
        resources.close()
        print("ERROR: %s" % exc, file=sys.stderr)
        print("The camera/vision dependency stack could not be initialized.", file=sys.stderr)
        return 2

    detected_count = processed_count = 0
    eyes = EyeStateFilter()
    try:
        for number in range(args.frames):
            observation = analyzer.analyze(camera.read(), time.monotonic(), bgr=bgr)
            processed_count += 1
            if observation.detected:
                detected_count += 1
                closed = eyes.update(observation.blink_l, observation.blink_r)
                if args.details:
                    print("detected=True yaw=%s pitch=%s roll=%s blink_l=%s blink_r=%s ear_l=%s ear_r=%s" %
                          ("%.1f" % observation.yaw if observation.pose_valid else "unknown",
                           "%.1f" % observation.pitch if observation.pose_valid else "unknown",
                           "%.1f" % observation.roll if observation.pose_valid else "unknown",
                           "unknown" if observation.blink_l is None else "%.3f" % observation.blink_l,
                           "unknown" if observation.blink_r is None else "%.3f" % observation.blink_r,
                           "unknown" if observation.ear_l is None else "%.3f" % observation.ear_l,
                          "unknown" if observation.ear_r is None else "%.3f" % observation.ear_r)
                          + " pose_valid=%s" % observation.pose_valid, flush=True)
                else:
                    print("unknown" if closed is None else ("sleep" if closed else "awake"), flush=True)
            else:
                eyes.reset()
                print("none" if not args.details else "detected=False", flush=True)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        pass
    finally:
        resources.close()
    detection_rate = 100.0 * detected_count / processed_count if processed_count else 0.0
    summary = "summary: %d/%d frames detected (%.1f%%); none=%d" % (
        detected_count, processed_count, detection_rate, processed_count - detected_count)
    if args.details:
        print(summary)
    else:
        logging.info(summary)
    return 0 if detected_count else 1


if __name__ == "__main__":
    raise SystemExit(main())

