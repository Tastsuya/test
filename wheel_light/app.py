#!/usr/bin/env python3
import argparse
import logging
import queue
import signal
import threading
import time
from pathlib import Path
from contextlib import ExitStack

from wheel_light.core.clock import Clock
from wheel_light.core.config import ConfigError, load_config
from wheel_light.core.controller import Controller
from wheel_light.core.detectors import make_detectors as _make_detectors
from wheel_light.core.models import WheelState
from wheel_light.core.presence_judge import PresenceJudge
from wheel_light.drivers.sim import SimAudio, SimLed, SimLock, SimWheel
from wheel_light.drivers.audio import AudioPlayer
from wheel_light.drivers.camera import Picamera2Source
from wheel_light.drivers.face_analyzer import FaceAnalyzer, OpenCVFaceAnalyzer
from wheel_light.drivers.gpio import RealGpio
from wheel_light.drivers.led import LedController
from wheel_light.drivers.lock import LockController
from wheel_light.drivers.motor import LegoMotorDriver
from wheel_light.drivers.pir_reader import PirReader
from wheel_light.drivers.tag_reader import TagReader
from wheel_light.drivers.wheel import WheelController
from wheel_light.drivers.drowsy_model import prepare_model, attach_prediction


def build_controller(config, sim=False):
    clock = Clock()
    events, observations = queue.Queue(), queue.Queue(maxsize=64)
    d, detectors = _make_detectors(config)
    if sim:
        wheel, led, audio, lock = SimWheel(events, clock.now), SimLed(), SimAudio(), SimLock()
        resources = []
    else:
        gpio = RealGpio()
        wheel = WheelController(
            LegoMotorDriver(config.get("wheel", "motor_port"), config.raw.getfloat("wheel", "speed")),
            events, config.raw.getfloat("wheel", "gear_ratio"),
            config.raw.getfloat("wheel", "position_tol_deg"),
            config.raw.getfloat("wheel", "move_timeout_s"),
            config.raw.getfloat("wheel", "alert_swing_deg"),
            alert_step_deg=config.raw.getfloat("wheel", "alert_step_deg", fallback=0),
            alert_step_pause_s=config.raw.getfloat("wheel", "alert_step_pause_s", fallback=1))
        lock = LockController(
            LegoMotorDriver(config.get("lock", "motor_port"), config.raw.getfloat("lock", "speed")),
            events, config.raw.getfloat("lock", "locked_deg"),
            config.raw.getfloat("lock", "unlocked_deg"),
            config.raw.getfloat("wheel", "position_tol_deg"),
            config.raw.getfloat("lock", "move_timeout_s"))
        led = LedController(gpio, config.raw.getint("pins", "led"),
                             config.raw.getfloat("led", "alert_blink_hz"))
        audio_path = Path(config.get("audio", "file"))
        if not audio_path.is_absolute():
            audio_path = config.path.parent / audio_path
        audio = AudioPlayer(str(audio_path), config.get("audio", "output_device"),
                            config.raw.getint("audio", "alert_volume"))
        resources = [gpio, wheel, lock, led]
    controller = Controller(clock, events, observations,
                      PresenceJudge(config.raw.getfloat("presence", "absence_timeout_s"),
                                    config.raw.getfloat("presence", "face_grace_s")),
                      detectors, wheel, led, audio, lock,
                      wheel_state=WheelState(), rest_cooldown_s=config.raw.getfloat("rest", "cooldown_s"),
                      rest_max_s=config.raw.getfloat("rest", "max_s"))
    controller.warmup_s = config.raw.getfloat("presence", "warmup_s")
    return controller, events, observations, resources


def start_real_inputs(config, events, observations, resources, detector="opencv", face_detector="auto", model_worker=None):
    with ExitStack() as startup:
        gpio = resources[0]
        pir = PirReader(gpio, config.raw.getint("pins", "pir"), events)
        tag = TagReader()
        startup.callback(tag.close)
        camera = Picamera2Source(config.raw.getint("camera", "width"),
                                 config.raw.getint("camera", "height"),
                                 config.raw.getint("camera", "fps"))
        startup.callback(camera.close)
        if detector == "mediapipe":
            model_path = config.path.parent / "assets" / "models" / "face_landmarker.task"
            analyzer = FaceAnalyzer(str(model_path))
        else:
            analyzer = OpenCVFaceAnalyzer(
                ear_closed=config.raw.getfloat("blink", "ear_closed", fallback=.18),
                ear_open=config.raw.getfloat("blink", "ear_open", fallback=.24), face_detector=face_detector)
        startup.pop_all()
    stop = threading.Event()

    def vision_loop():
        while not stop.is_set():
            try:
                frame = camera.read()
                observation = analyzer.analyze(frame, time.monotonic(), bgr=False)
                attach_prediction(model_worker, analyzer, observation)
                try:
                    observations.put_nowait(observation)
                except queue.Full:
                    try:
                        observations.get_nowait()
                    except queue.Empty:
                        pass
                    observations.put_nowait(observation)
            except Exception:
                logging.getLogger(__name__).exception("vision frame failed")
                time.sleep(0.1)

    pir.start()
    threading.Thread(target=tag.run, args=(events,), kwargs={"stop_event": stop},
                     name="tag", daemon=True).start()
    threading.Thread(target=vision_loop, name="vision", daemon=True).start()
    return stop, pir, tag, camera, analyzer


def _full_main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default=str(Path(__file__).parent / "config.ini"))
    parser.add_argument("--mode", choices=("full", "drowsy", "study", "lock", "session"), default="full",
                        help="full system, drowsiness only, or study/rest control")
    parser.add_argument("--sim", action="store_true", help="run without Raspberry Pi hardware")
    parser.add_argument("--detector", choices=("opencv", "mediapipe"), default="opencv")
    parser.add_argument("--face-detector", choices=("auto", "dnn", "haar"), default="auto")
    parser.add_argument("--model-mode", choices=("off", "shadow", "assist"))
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        config = load_config(args.config)
        if args.model_mode is not None:
            config.raw.set("drowsy_model", "mode", args.model_mode)
    except ConfigError as exc:
        parser.error(str(exc))
    model_worker = prepare_model(config) if not args.sim else None
    try:
        controller, events, observations, resources = build_controller(config, args.sim)
    except BaseException:
        if model_worker is not None:
            model_worker.close()
        raise
    input_resources = None
    signal.signal(signal.SIGTERM, lambda *_: setattr(controller, "shutdown_requested", True))
    try:
        if not args.sim:
            input_resources = start_real_inputs(config, events, observations, resources, args.detector, args.face_detector,
                                                model_worker=model_worker)
        while not controller.shutdown_requested:
            controller.tick()
            time.sleep(0.1)
    except KeyboardInterrupt:
        controller.shutdown_requested = True
    finally:
        if input_resources is not None:
            stop, pir, tag, camera, analyzer = input_resources
            stop.set()
            pir.close()
            tag.close()
            camera.close()
            analyzer.close()
        for resource in reversed(resources[:4]):
            if hasattr(resource, "close"):
                resource.close()
            elif hasattr(resource, "cleanup"):
                resource.cleanup()
        if model_worker is not None:
            model_worker.close()
    return 0


def main(argv=None):
    mode_parser = argparse.ArgumentParser(add_help=False)
    mode_parser.add_argument("--mode", choices=("full", "drowsy", "study", "lock", "session"), default="full")
    mode_parser.add_argument("--train", action="store_true")
    selected, remaining = mode_parser.parse_known_args(argv)
    if selected.train:
        from .training import main as run_training
        return run_training(remaining)
    if selected.mode == "lock":
        from .tools.card_lock import main as run_card_lock
        return run_card_lock(remaining)
    if selected.mode == "session":
        from .session import main as run_session
        return run_session(remaining)
    if selected.mode == "drowsy":
        from .runtime import main as run_drowsy
        return run_drowsy(remaining, motor_default=True)
    if selected.mode == "study":
        from .runtime import main as run_study
        return run_study(remaining, motor_default=True, study_default=True)
    return _full_main(remaining)


if __name__ == "__main__":
    raise SystemExit(main())
