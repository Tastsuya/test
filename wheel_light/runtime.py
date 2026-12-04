#!/usr/bin/env python3
"""Run camera/motor/audio drowsiness alerts, optionally with focus and rest control."""
import argparse
from contextlib import ExitStack
import logging
import math
from pathlib import Path
import queue
import signal
import threading
import time

from .core.config import load_config, make_detector_config
from .core.drowsy_alert import DrowsyAudioAlert
from .core.clock import Clock
from .core.controller import Controller
from .core.detectors import make_detectors
from .core.models import SystemState
from .core.presence_judge import PresenceJudge
from .core.rotation_plan import state_at_position
from .core.vision_metrics import status_lines
from .drivers.audio import AudioPlayer
from .drivers.motor import LegoMotorDriver
from .drivers.wheel import WheelController
from .drivers.sim import SimAudio, SimLed, SimLock, SimWheel
from .drivers.drowsy_model import prepare_model, attach_prediction

LOGGER = logging.getLogger(__name__)


def build_wheel(config, args, events=None):
    port = args.motor_port or config.get("wheel", "motor_port")
    speed = args.motor_speed if args.motor_speed is not None else config.raw.getfloat("wheel", "speed")
    swing = args.swing_deg if args.swing_deg is not None else config.raw.getfloat("wheel", "alert_swing_deg")
    step = args.step_deg if args.step_deg is not None else config.raw.getfloat("wheel", "alert_step_deg", fallback=0)
    pause = (args.step_pause if args.step_pause is not None else
             config.raw.getfloat("wheel", "alert_step_pause_s", fallback=1))
    if not math.isfinite(speed) or not 0 < speed <= 100:
        raise ValueError("motor speed must be in 0..100")
    if not math.isfinite(swing) or not 0 < swing <= 360:
        raise ValueError("swing degrees must be in 0..360")
    if not math.isfinite(step) or not 0 <= step <= 360:
        raise ValueError("step degrees must be in 0..360 (0 means continuous)")
    if not math.isfinite(pause) or pause < 0:
        raise ValueError("step pause must be nonnegative and finite")
    LOGGER.info("観覧車モーターの初期化を開始: ポート%s / 速度%.1f", port, speed)
    motor = LegoMotorDriver(port, speed)
    try:
        wheel = WheelController(
            motor, events if events is not None else queue.Queue(), gear_ratio=config.raw.getfloat("wheel", "gear_ratio"),
            tolerance=config.raw.getfloat("wheel", "position_tol_deg"),
            timeout=config.raw.getfloat("wheel", "move_timeout_s"), alert_swing_deg=swing,
            initial_position_deg=args.wheel_position, alert_step_deg=step, alert_step_pause_s=pause)
    except BaseException:
        motor.stop()
        motor.release()
        raise
    LOGGER.info("モーター有効: ポート%s / 速度%.1f / 往復角度%.1f° / 現在位置を%.1f°として開始",
                port, speed, swing, args.wheel_position)
    if step:
        LOGGER.info("回転方法: %.1f°刻み / 各移動後に%.1f秒停止", step, pause)
    return wheel


def test_motor(wheel, stop):
    """Move once, then return to the startup reference, without camera/audio."""
    from .core.models import WheelState
    from .core.rotation_plan import RotationPlan
    origin = wheel.position_deg
    if wheel.alert_swing_deg == 360 and origin not in (0.0, 360.0):
        raise ValueError("360 degree motor test requires --wheel-position 0 or 360")
    direction = 1 if origin + wheel.alert_swing_deg <= 360 else -1
    target = origin + direction * wheel.alert_swing_deg

    def move(delta, destination):
        wheel.rotate_gondola(RotationPlan(delta, WheelState(destination)))
        while not wheel.wait_until_idle(0.05):
            if stop.is_set():
                return False
        if wheel.error:
            raise RuntimeError(wheel.error)
        return not stop.is_set()

    LOGGER.info("モーター単体確認: %.1f° → %.1f° → %.1f°", origin, target, origin)
    if move(target - origin, target) and move(origin - wheel.position_deg, origin):
        LOGGER.info("モーター単体確認完了: 現在位置=%.1f°", wheel.position_deg)


def build_study_controller(config, events, observations, wheel, audio, position):
    clock = Clock()
    _, detectors = make_detectors(config)
    controller = Controller(
        clock, events, observations,
        PresenceJudge(config.raw.getfloat("presence", "absence_timeout_s"),
                      config.raw.getfloat("presence", "face_grace_s")),
        detectors, wheel, SimLed(), audio, SimLock(), wheel_state=state_at_position(position),
        rest_cooldown_s=config.raw.getfloat("rest", "cooldown_s"),
        rest_max_s=config.raw.getfloat("rest", "max_s"))
    # This mode deliberately monitors continuously without a PIR sensor.
    # HIGH keeps presence enabled and disables PIR-dependent prone inference.
    controller.pir_high = True
    controller.tick()
    return controller


def report_study(controller):
    now = controller.clock.now()
    rest_elapsed = (now - controller.rest_start_t if controller.state == SystemState.RESTING else 0.0)
    cooldown = (max(0.0, controller.rest_cooldown_s - (now - controller.last_rest_start_t))
                if controller.last_rest_start_t is not None else 0.0)
    LOGGER.info("STATE: %s / 休憩経過%.1fs / 次の休憩まで%.1fs / 位置%.1f° / カウント%d / 方向%+d%s",
                controller.state.value, rest_elapsed, cooldown, controller.wheel.position_deg,
                controller.wheel_state.rest_count, controller.wheel_state.direction,
                " / 回転完了待ち" if controller.pending_rest_plan else "")
    if controller.last_metrics:
        LOGGER.info(" / ".join(status_lines(controller.last_metrics)))


def main(argv=None, motor_default=False, study_default=False):
    root = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=str(root / "config.ini"))
    parser.add_argument("--camera", choices=("picamera2", "opencv"), default="picamera2")
    parser.add_argument("--index", type=int, default=0)
    parser.add_argument("--detector", choices=("opencv", "mediapipe"), default="opencv")
    parser.add_argument("--face-detector", choices=("auto", "dnn", "haar"), default="auto",
                        help="OpenCV face boxes: auto prefers the local DNN model")
    parser.add_argument("--model", help="lbfmodel.yaml (opencv) or face_landmarker.task (mediapipe) path")
    parser.add_argument("--ear-closed", type=float, help="OpenCV closed-eye EAR threshold")
    parser.add_argument("--ear-open", type=float, help="OpenCV open-eye EAR threshold")
    parser.add_argument("--audio-file", help="override configured alert audio")
    parser.add_argument("--output-device", help="ALSA device, e.g. plughw:CARD=Headphones,DEV=0")
    parser.add_argument("--test-audio", action="store_true", help="play for three seconds without camera")
    parser.add_argument("--motor", action="store_true", default=motor_default, help="enable wheel swing on drowsiness")
    parser.add_argument("--no-motor", action="store_false", dest="motor", help="camera control without a real motor")
    parser.set_defaults(motor=motor_default)
    parser.add_argument("--mute", action="store_true", help="disable real audio output")
    parser.add_argument("--test-motor", action="store_true", help="one motor round trip without camera/audio")
    parser.add_argument("--motor-port", choices=("A", "B", "C", "D"))
    parser.add_argument("--motor-speed", type=float)
    parser.add_argument("--swing-deg", type=float, help="override swing angle; 360 sweeps between 0 and 360 degrees")
    parser.add_argument("--step-deg", type=float, help="alert step size; uses [wheel] alert_step_deg by default; 0 is continuous")
    parser.add_argument("--step-pause", type=float, help="pause after each alert step; default 1 second")
    parser.add_argument("--wheel-position", type=float, default=0.0,
                        help="startup position within the manually established 0..360 degree range")
    parser.add_argument("--frames", type=int, default=0, help="stop after N frames; 0 runs until Ctrl+C")
    parser.add_argument("--interval", type=float, default=0.05)
    parser.add_argument("--details", action="store_true", help="print frame metrics")
    parser.add_argument("--model-mode", choices=("off", "shadow", "assist"), help="写真モデルの使用方法")
    args = parser.parse_args(argv)
    if args.frames < 0 or not 0 <= args.interval <= 0.2:
        parser.error("frames must be >= 0; interval must be between 0 and 0.2 seconds")
    if not math.isfinite(args.wheel_position) or not 0 <= args.wheel_position <= 360:
        parser.error("wheel-position must be in 0..360 degrees")
    if args.test_motor and args.test_audio:
        parser.error("choose either --test-motor or --test-audio")
    if args.test_audio and args.mute:
        parser.error("--test-audio cannot be combined with --mute")
    if study_default:
        try:
            state_at_position(args.wheel_position)
        except ValueError as exc:
            parser.error(str(exc))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if study_default:
        LOGGER.info("MODE: study / 居眠り・集中度・休憩管理（カメラ・観覧車・音楽）")
        LOGGER.info("常時在席として監視します。PIR・うつぶせ検知・LED・RFID・ロックはこのモードの対象外です。")
    elif motor_default:
        LOGGER.info("MODE: drowsy / 居眠り検知モード（カメラ・観覧車・音楽）")
    stop = threading.Event()
    previous_handler = signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        config = load_config(args.config)
        if args.model_mode is not None:
            config.raw.set("drowsy_model", "mode", args.model_mode)
        detector_config = make_detector_config(config)
        if detector_config.drowsy_closed_s <= 0 or detector_config.wake_open_s <= 0:
            raise ValueError("drowsy.closed_s and wake.open_s must be positive")
        path = Path(args.audio_file or config.get("audio", "file"))
        if not path.is_absolute():
            path = config.path.resolve().parent / path
        device = args.output_device or config.get("audio", "output_device")
        with ExitStack() as stack:
            if args.test_motor:
                wheel = build_wheel(config, args)
                stack.callback(wheel.close)
                test_motor(wheel, stop)
                return 0
            model_worker = None
            if not args.test_audio:
                model_worker = prepare_model(config)
                if model_worker is not None:
                    stack.callback(model_worker.close)
            audio = (SimAudio() if args.mute else
                     AudioPlayer(str(path), device, config.raw.getint("audio", "alert_volume")))
            stack.callback(audio.close)
            audio.check_available()
            LOGGER.info("警告音: %s / 出力: %s", path, "無音" if args.mute else device)
            if args.test_audio:
                audio.play_alert()
                deadline = time.monotonic() + 3
                while not stop.wait(0.05) and time.monotonic() < deadline:
                    if audio.error:
                        raise RuntimeError(audio.error)
                if audio.error:
                    raise RuntimeError(audio.error)
                return 0

            from .drivers.face_analyzer import FaceAnalyzer, OpenCVFaceAnalyzer
            if args.detector == "mediapipe":
                model = Path(args.model) if args.model else root / "assets/models/face_landmarker.task"
                if not args.model and not model.is_file():
                    model = root.parent / "assets/models/face_landmarker.task"
                if not model.is_file():
                    raise RuntimeError("face model not found: %s" % model)
                analyzer = FaceAnalyzer(str(model))
            else:
                analyzer = OpenCVFaceAnalyzer(
                    model_path=args.model,
                    face_detector=args.face_detector,
                    ear_closed=(args.ear_closed if args.ear_closed is not None else
                                config.raw.getfloat("blink", "ear_closed", fallback=0.18)),
                    ear_open=(args.ear_open if args.ear_open is not None else
                              config.raw.getfloat("blink", "ear_open", fallback=0.24)))
                LOGGER.info("OpenCVのまぶたの開きと顔向き推定で判定します。顔向きが不明な間は居眠り開始を保留します。")
                LOGGER.info("目の開閉しきい値: EAR閉眼<=%.3f / 開眼>=%.3f", analyzer.ear_closed, analyzer.ear_open)
            stack.callback(analyzer.close)
            if args.camera == "picamera2":
                from .drivers.camera import Picamera2Source
                camera = Picamera2Source(config.raw.getint("camera", "width"),
                                         config.raw.getint("camera", "height"),
                                         config.raw.getint("camera", "fps"))
                bgr = False
            else:
                from .drivers.camera import OpenCVCamera
                camera = OpenCVCamera(args.index, config.raw.getint("camera", "width"),
                                      config.raw.getint("camera", "height"),
                                      config.raw.getint("camera", "fps"))
                bgr = True
            stack.callback(camera.close)
            events = queue.Queue()
            wheel = build_wheel(config, args, events=events) if args.motor else None
            if wheel is not None:
                stack.callback(wheel.close)
            else:
                LOGGER.info("モーター無効: 実際の回転は行いません。")
            controller = alert = None
            if study_default:
                observations = queue.Queue()
                control_wheel = wheel if wheel is not None else SimWheel(events, time.monotonic, args.wheel_position)
                controller = build_study_controller(config, events, observations, control_wheel, audio, args.wheel_position)
                # Stop audio before wheel shutdown can wait for a return move.
                stack.callback(audio.stop)
                LOGGER.info("休憩条件: 横向き%.1f秒 または 閉眼割合%.1f%%超（有効%.1f秒以上） / 復帰%.1f秒 / 間隔%.1f秒 / 上限%.1f秒",
                            detector_config.yaw_hold_s, detector_config.closed_ratio_limit * 100,
                            detector_config.min_fill_s, detector_config.rest_end_hold_s,
                            controller.rest_cooldown_s, controller.rest_max_s)
            else:
                alert = DrowsyAudioAlert(audio, detector_config, wheel=wheel,
                                        model_mode=config.get("drowsy_model", "mode"),
                                        model_threshold=config.raw.getfloat("drowsy_model", "threshold"),
                                        model_hold_s=config.raw.getfloat("drowsy_model", "hold_s"))
                stack.callback(alert.close)
                LOGGER.info("常時監視開始: 閉眼%.1f秒で音楽開始、開眼%.1f秒で停止して監視継続。Ctrl+Cで終了。",
                            detector_config.drowsy_closed_s, detector_config.wake_open_s)
            count = 0
            last_status_t = None
            while not stop.is_set() and (args.frames == 0 or count < args.frames):
                frame = camera.read()
                observation = analyzer.analyze(frame, time.monotonic(), bgr=bgr)
                attach_prediction(model_worker, analyzer, observation)
                if controller is not None:
                    observations.put(observation)
                    controller.tick()
                    if audio.error:
                        raise RuntimeError(audio.error)
                    if wheel is not None and wheel.error:
                        raise RuntimeError("モーター異常: %s" % wheel.error)
                    count += 1
                    if args.details or last_status_t is None or observation.t - last_status_t >= 1.0:
                        report_study(controller)
                        last_status_t = observation.t
                    stop.wait(args.interval)
                    continue
                transition = alert.update(observation)
                if transition == "DROWSY":
                    LOGGER.info("DROWSY: 眠気を検知 → 音楽開始%s", "・往復回転開始" if wheel else "")
                elif transition == "AWAKE":
                    LOGGER.info("AWAKE: 起床を検知 → 音楽停止%s、監視継続",
                                "・往復停止、警告開始位置へ復帰" if wheel else "")
                if audio.error:
                    raise RuntimeError(audio.error)
                if wheel is not None and wheel.error:
                    raise RuntimeError("モーター異常: %s" % wheel.error)
                count += 1
                if last_status_t is None or observation.t - last_status_t >= 1.0:
                    closed_s = (max(0.0, observation.t - alert.drowsy.closed_since)
                                if alert.drowsy.closed_since is not None else 0.0)
                    LOGGER.info("MONITORING: 監視中 / 顔=%s / 目=%s / 閉眼継続=%.1f/%.1f秒 / 音楽=%s / 処理フレーム=%d",
                                "あり" if observation.detected else "なし",
                                "不明" if alert.closed is None else ("閉" if alert.closed else "開"),
                                closed_s, detector_config.drowsy_closed_s,
                                "再生中" if alert.alerting else "停止中", count)
                    LOGGER.info("MODEL: mode=%s / score=%s / probabilities=%s", config.get("drowsy_model", "mode"),
                                "unknown" if observation.model_score is None else "%.3f" % observation.model_score,
                                observation.model_probabilities)
                    if alert.reset_reason:
                        LOGGER.info("判定待ち: %s", alert.reset_reason)
                    if wheel is not None:
                        LOGGER.info("MOTOR: 位置=%.1f° / %s", wheel.position_deg,
                                    "動作中" if not wheel.is_idle() else "待機中")
                    last_status_t = observation.t
                if args.details:
                    LOGGER.info("face=%s closed=%s yaw=%s pitch=%s alert=%s",
                                observation.detected, alert.closed,
                                "%.1f" % observation.yaw if observation.detected and observation.pose_valid else "unknown",
                                "%.1f" % observation.pitch if observation.detected and observation.pose_valid else "unknown",
                                alert.alerting)
                    if alert.reset_reason:
                        LOGGER.info("判定タイマーのリセット: %s", alert.reset_reason)
                stop.wait(args.interval)
            if stop.is_set():
                LOGGER.info("終了要求を受信しました。音楽を停止して監視を終了します。")
            else:
                LOGGER.info("指定した%dフレームの監視が完了しました。常時監視する場合は --frames を外してください。",
                            args.frames)
    except KeyboardInterrupt:
        LOGGER.info("終了します。音楽を停止します。")
    except Exception as exc:
        LOGGER.error("停止しました: %s", exc)
        return 2
    finally:
        signal.signal(signal.SIGTERM, previous_handler)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
