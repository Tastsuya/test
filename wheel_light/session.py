#!/usr/bin/env python3
"""カードで勉強開始・終了、勉強中の居眠りで観覧車と音楽を動かす。"""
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
from .core.events import Event, EventType
from .core.lock_plan import TagFilter
from .core.indicator import StudyIndicator
from .core.models import SystemState
from .core.rotation_plan import state_at_position
from .core.session import StudySession
from .drivers.audio import AudioPlayer
from .drivers.camera import OpenCVCamera, Picamera2Source
from .drivers.drowsy_model import attach_prediction, prepare_model
from .drivers.face_analyzer import OpenCVFaceAnalyzer
from .drivers.lock import LockController
from .drivers.indicator import IndicatorLeds
from .drivers.motor import LegoMotorDriver
from .drivers.rc522 import open_reader
from .drivers.sim import SimAudio, SimLock, SimWheel
from .drivers.tag_reader import TagReader
from .drivers.white_led import WhiteLedController
from .drivers.color_led import ColorLedController, validate_buildhat_pins
from .runtime import build_wheel
from .photos import model_directory

LOGGER = logging.getLogger(__name__)


def report_session(session, observation, model_status):
    alert = session.alert
    eyes = "待機" if alert is None else ("判定不能" if alert.closed is None else ("閉" if alert.closed else "開"))
    closed_s = (0 if alert is None or alert.drowsy.closed_since is None else
                max(0, observation.t - alert.drowsy.closed_since))
    held = "警告中" if alert is not None and alert.alerting else "%.1f/%.1f秒" % (closed_s, session.detector_config.drowsy_closed_s)
    probability = model_status
    if model_status == "ready":
        if alert is None:
            probability = "待機中"
        elif not observation.detected:
            probability = "顔未検出"
        elif session.model_probability is None:
            probability = "推論待ち（有効な結果なし）"
        else:
            probability = "%.3f" % session.model_probability
    if session.state == SystemState.RESTING:
        reason = '定期休憩中（残り%.1f秒）・居眠り判定を保留' % max(0, session.rest_until - observation.t)
    elif alert is None:
        reason = "施錠完了待ち" if session.state == SystemState.STARTING else "開始カード待ち"
    elif alert.alerting:
        reason = "警告中"
    elif alert.reset_reason:
        reason = alert.reset_reason
    elif alert.closed is None:
        reason = "目判定不能（写真モデルの結果を確認）"
    elif alert.closed is False:
        reason = "開眼"
    elif (abs(observation.yaw) > session.detector_config.drowsy_max_yaw_deg
          or abs(observation.pitch) > session.detector_config.drowsy_max_pitch_deg):
        reason = "顔向きが閉眼による居眠り開始条件外"
    else:
        reason = "閉眼継続中"
    LOGGER.info("SESSION_STATE: %s / 顔=%s / 目=%s / 閉眼継続=%s / 眠そう・寝ている確率=%s / ロック=%s / 観覧車=%.1f°",
                session.state.value, "あり" if observation.detected else "なし", eyes, held, probability,
                session.lock.state().value, session.wheel.position_deg)

    def number(value):
        return "不明" if value is None else "%.3f" % value

    LOGGER.info("SESSION_VISION: EAR左=%s 右=%s / yaw=%s pitch=%s / frame_dt=%s / 判定理由=%s",
                number(observation.ear_l), number(observation.ear_r),
                number(observation.yaw) if observation.detected and observation.pose_valid else "不明",
                number(observation.pitch) if observation.detected and observation.pose_valid else "不明",
                number(session.frame_dt), reason)


def finish_session(session, timeout):
    session.end("SHUTDOWN")
    deadline = time.monotonic() + timeout
    while (session.unlock_pending or session.lock.busy()) and time.monotonic() < deadline:
        session.service()
        time.sleep(.02)
    if session.unlock_pending or session.lock.busy():
        session.failed = True
        LOGGER.error("終了時の解錠完了を確認できませんでした。ロックの状態を確認してください。")


def main(argv=None):
    root = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=str(root / "config.ini"))
    parser.add_argument("--camera", choices=("picamera2", "opencv"), default="picamera2")
    parser.add_argument("--index", type=int, default=0)
    parser.add_argument("--face-detector", choices=("auto", "dnn", "haar"), default="dnn")
    parser.add_argument("--model-mode", choices=("off", "shadow", "assist"))
    parser.add_argument("--wheel-position", type=float, default=0)
    parser.add_argument("--motor-port", choices=("A", "B", "C", "D"))
    parser.add_argument("--motor-speed", type=float)
    parser.add_argument("--lock-speed", type=float, default=10)
    parser.add_argument("--swing-deg", type=float)
    parser.add_argument("--step-deg", type=float)
    parser.add_argument("--step-pause", type=float)
    parser.add_argument("--no-motor", action="store_true", help="観覧車（A）の回転を模擬する")
    parser.add_argument("--no-lock", action="store_true", help="ロック（B）の施錠・解錠を模擬する")
    parser.add_argument("--no-white-led", action="store_true", help="白色LEDの実機制御を無効にする")
    parser.add_argument("--color-led", action="store_true", help="カラーLEDを有効にする（認証後・起床後は全点灯、警告時は演出）")
    parser.add_argument("--no-color-led", action="store_false", dest="color_led", help="カラーLEDの制御を無効にする")
    parser.add_argument("--color-data-pin", type=int, choices=(11, 31), default=31,
                        help="カラーLED DATAの物理ピン番号（Build HAT併用時は31）")
    parser.add_argument("--color-latch-pin", type=int, choices=(15, 33), default=33,
                        help="カラーLED LATCHの物理ピン番号（Build HAT併用時は33）")
    parser.add_argument("--indicator", action="store_true", help="認証後に4個のLEDを点灯し、順番に消灯する")
    parser.add_argument("--no-indicator", action="store_false", dest="indicator", help="4個のLEDを無効にする")
    indicator_interval = parser.add_mutually_exclusive_group()
    indicator_interval.add_argument("--indicator-seconds", type=float, default=15,
                                    help="LEDを1個消灯する間隔（秒、既定15）")
    indicator_interval.add_argument("--indicator-minutes", type=float,
                                    help="LEDを1個消灯する間隔を分で指定（旧オプション）")
    parser.add_argument('--rest-interval-seconds', type=float, default=60,
                        help='起床状態から休憩に入るまでの秒数（既定60、0で無効）')
    parser.add_argument('--rest-seconds', type=float, default=15,
                        help='定期休憩の長さ（秒、既定15）')
    parser.add_argument("--mute", action="store_true")
    parser.add_argument("--frames", type=int, default=0, help="0はCtrl+Cまで継続")
    parser.add_argument("--interval", type=float, default=.05)
    parser.add_argument("--details", action="store_true")
    args = parser.parse_args(argv)
    if args.frames < 0 or not math.isfinite(args.interval) or not 0 <= args.interval <= .2:
        parser.error("frames must be >= 0; interval must be in 0..0.2")
    if not math.isfinite(args.lock_speed) or not 0 < args.lock_speed <= 100:
        parser.error("lock-speed must be in 0..100")
    if not math.isfinite(args.rest_interval_seconds) or args.rest_interval_seconds < 0:
        parser.error('rest-interval-seconds must be nonnegative and finite')
    if not math.isfinite(args.rest_seconds) or args.rest_seconds <= 0:
        parser.error('rest-seconds must be positive and finite')
    indicator_interval_s = (args.indicator_minutes * 60 if args.indicator_minutes is not None
                            else args.indicator_seconds)
    if not math.isfinite(indicator_interval_s) or indicator_interval_s <= 0:
        parser.error("indicator interval must be positive and finite")
    try:
        state_at_position(args.wheel_position)
    except ValueError as exc:
        parser.error(str(exc))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    stop = threading.Event()
    previous_handler = signal.signal(signal.SIGTERM, lambda *_: stop.set())
    session = None
    try:
        config = load_config(args.config)
        if args.model_mode is not None:
            config.raw.set("drowsy_model", "mode", args.model_mode)
        if not args.no_motor and not args.no_lock and (args.motor_port or config.get("wheel", "motor_port")) == config.get("lock", "motor_port"):
            raise ValueError("観覧車とロックのモーターポートを分けてください。")
        if args.color_led and (not args.no_motor or not args.no_lock):
            validate_buildhat_pins(args.color_data_pin, args.color_latch_pin)
        detector_config = make_detector_config(config)
        with ExitStack() as stack:
            model = prepare_model(config)
            if config.get("drowsy_model", "mode") == "off":
                model_status = "無効（設定off）"
            elif model is not None:
                model_status = "ready"
            elif not (model_directory(config) / "drowsy.pt").is_file():
                model_status = "未学習（モデルなし）"
            else:
                model_status = "使用不可（起動ログを確認）"
            if model is not None:
                stack.callback(model.close)
            audio_path = Path(config.get("audio", "file"))
            if not audio_path.is_absolute():
                audio_path = config.path.resolve().parent / audio_path
            audio = SimAudio() if args.mute else AudioPlayer(str(audio_path), config.get("audio", "output_device"),
                                                           config.raw.getint("audio", "alert_volume"))
            stack.callback(audio.close)
            audio.check_available()
            analyzer = OpenCVFaceAnalyzer(face_detector=args.face_detector,
                                         ear_closed=config.raw.getfloat("blink", "ear_closed"),
                                         ear_open=config.raw.getfloat("blink", "ear_open"))
            LOGGER.info("適用設定: %s / EAR閉眼<=%.6f / 開眼>=%.6f", config.path.resolve(),
                        config.raw.getfloat("blink", "ear_closed"), config.raw.getfloat("blink", "ear_open"))
            stack.callback(analyzer.close)
            dimensions = dict(width=config.raw.getint("camera", "width"), height=config.raw.getint("camera", "height"),
                              fps=config.raw.getint("camera", "fps"))
            camera = Picamera2Source(**dimensions) if args.camera == "picamera2" else OpenCVCamera(index=args.index, **dimensions)
            stack.callback(camera.close)
            events = queue.Queue()
            wheel = SimWheel(events, time.monotonic, args.wheel_position) if args.no_motor else build_wheel(config, args, events)
            if not args.no_motor:
                stack.callback(wheel.close)
            else:
                LOGGER.info("観覧車の実回転は無効です（観覧車用モーターは初期化しません）。")
            lock = SimLock()
            if not args.no_lock:
                lock_motor = LegoMotorDriver(config.get("lock", "motor_port"), args.lock_speed)
                stack.callback(lock_motor.close)
                lock = LockController(lock_motor, events, config.raw.getfloat("lock", "locked_deg"),
                                      config.raw.getfloat("lock", "unlocked_deg"),
                                      config.raw.getfloat("wheel", "position_tol_deg"),
                                      config.raw.getfloat("lock", "move_timeout_s"))
                stack.callback(lock.close)
                LOGGER.info("ロッカー有効: ポート%s / 施錠%.1f° / 解錠%.1f° / 速度%.1f / カード認証後に動作",
                            config.get("lock", "motor_port"), config.raw.getfloat("lock", "locked_deg"),
                            config.raw.getfloat("lock", "unlocked_deg"), args.lock_speed)
            else:
                LOGGER.info("スマホ収納のロックモーターは無効です。施錠・解錠は模擬動作になります（Build HAT未使用）。"
                            if args.no_motor else "スマホ収納のロックモーターは無効です。施錠・解錠は模擬動作になります。")
            tags = TagFilter([[int(value) for value in uid.split(",")] for uid in config.get("lock", "tag_uids").split(";")],
                             config.raw.getfloat("lock", "tag_debounce_s"))
            rst_pin = config.raw.getint("rfid", "rst_pin")
            reader = TagReader(open_reader(rst_pin=rst_pin))
            LOGGER.info("カードリーダー有効: SPI0 CE0 / RST=物理%d番", rst_pin)
            stack.callback(reader.close)
            white_led = None
            if not args.no_white_led:
                white_led = (WhiteLedController(color_pins=(args.color_data_pin, args.color_latch_pin))
                             if args.color_led else WhiteLedController())
                stack.callback(white_led.close)
                LOGGER.info("白色LED有効: GPIO18（物理12番） / 認証後・起床後255 / 警告中は照明演出に連動（カラー無効時128）")
            color_led = None
            if args.color_led:
                color_led = ColorLedController(lock_gpio=white_led is None,
                                               data_pin=args.color_data_pin, latch_pin=args.color_latch_pin,
                                               lighting_io=white_led.color_io if white_led is not None else None)
                stack.callback(color_led.close)
                LOGGER.info("カラーLED有効: DATA=物理%d / CLOCK=物理13 / LATCH=物理%d / 認証後・起床後は全点灯・警告時は演出",
                            args.color_data_pin, args.color_latch_pin)
            indicator = None
            if args.indicator:
                # White LED already holds the shared LED GPIO lease, if enabled.
                indicator_leds = IndicatorLeds(lock_gpio=white_led is None and color_led is None)
                stack.callback(indicator_leds.close)
                indicator = StudyIndicator(indicator_leds, interval_s=indicator_interval_s)
                LOGGER.info("インジケーター有効: 物理16・18・22・32（GPIO23・24・25・12） / 認証後に全点灯 / %.1f秒ごとに消灯",
                            indicator_interval_s)
            reader_stop = threading.Event()

            def read_cards():
                try:
                    # RC522 cleanup resets all GPIOs; close it after the LED PWM.
                    reader.run(events, stop_event=reader_stop, release_s=max(1, tags.debounce_s),
                               close_on_exit=False)
                except Exception as exc:
                    events.put(Event(EventType.SHUTDOWN, time.monotonic(), {"error": "RFID: %s" % exc}))

            reader_thread = threading.Thread(target=read_cards, name="session-rfid", daemon=True)
            reader_thread.start()

            def close_reader():
                reader_stop.set()
                reader_thread.join(timeout=2)

            stack.callback(close_reader)
            session = StudySession(time.monotonic, events, tags, audio, wheel, lock, detector_config,
                                   model_mode=config.get("drowsy_model", "mode"),
                                   model_threshold=config.raw.getfloat("drowsy_model", "threshold"),
                                   model_hold_s=config.raw.getfloat("drowsy_model", "hold_s"),
                                   white_led=white_led, indicator=indicator, color_led=color_led,
                                   rest_interval_s=args.rest_interval_seconds, rest_duration_s=args.rest_seconds)
            stack.callback(finish_session, session, 2 * config.raw.getfloat("lock", "move_timeout_s") + 1)
            LOGGER.info("MODE: session / 登録済みカードで勉強開始・終了 / 開始で施錠、終了で解錠")
            LOGGER.info("SESSION_IDLE: カード待ち。勉強開始前は音楽・観覧車を動かしません。")
            if args.rest_interval_seconds > 0:
                LOGGER.info('定期休憩: 起床状態%.1f秒ごとに%.1f秒 / 1回の休憩で固定2系統を点滅・次の休憩で次の組へ / 白色255 / 終了時インジケーター再開 / ロッカーは施錠を維持',
                            args.rest_interval_seconds, args.rest_seconds)
            else:
                LOGGER.info('定期休憩は無効です。')
            LOGGER.info("居眠り条件: 閉眼%.1f秒 / 写真モデルの眠そう＋寝ている確率>=%.2fが%.1f秒 / 開眼%.1f秒で警告解除",
                        detector_config.drowsy_closed_s, config.raw.getfloat("drowsy_model", "threshold"),
                        config.raw.getfloat("drowsy_model", "hold_s"), detector_config.wake_open_s)
            if model is None:
                LOGGER.info("学習済みモデルが無効／未作成のため、現在は閉眼による警告を使います。")
            count, last_report = 0, None
            while not stop.is_set() and not session.shutdown_requested and (args.frames == 0 or count < args.frames):
                session.poll()
                if session.shutdown_requested:
                    break
                frame = camera.read()
                observation = analyzer.analyze(frame, time.monotonic(), bgr=args.camera == "opencv")
                if session.state in (SystemState.STUDYING, SystemState.DROWSY):
                    attach_prediction(model, analyzer, observation)
                elif model is not None:
                    model.submit(None, observation.t)
                session.observe(observation)
                if audio.error:
                    raise RuntimeError(audio.error)
                if wheel.error:
                    raise RuntimeError("観覧車異常: %s" % wheel.error)
                if session.failed:
                    raise RuntimeError("セッションの入力またはロックに異常が発生しました。")
                count += 1
                if args.details or last_report is None or observation.t - last_report >= 1:
                    report_session(session, observation, model_status)
                    last_report = observation.t
                stop.wait(args.interval)
    except KeyboardInterrupt:
        LOGGER.info("終了します。音楽を止め、警告回転を終了して解錠します。")
    except Exception as exc:
        LOGGER.error("セッションを停止しました: %s", exc)
        return 2
    finally:
        signal.signal(signal.SIGTERM, previous_handler)
    return 2 if session is not None and session.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
