#!/usr/bin/env python3
"""登録済みカードをかざすたびに、ポートBのロックを施錠・解錠する。"""
import argparse
from contextlib import ExitStack
import logging
import math
from pathlib import Path
import signal
import threading
import time

from ..core.config import load_config
from ..core.lock_plan import TagFilter
from ..drivers.motor import (LegoMotorDriver, initialization_deadline, move_to_absolute,
                             read_input_voltage, shortest_angle_delta)
from ..drivers.rc522 import open_reader
from ..drivers.tag_reader import TagReader

LOGGER = logging.getLogger(__name__)


def initial_state(angle, locked, unlocked, tolerance):
    if abs(shortest_angle_delta(locked, angle)) <= tolerance:
        return "LOCKED"
    if abs(shortest_angle_delta(unlocked, angle)) <= tolerance:
        return "OPEN"
    return "UNKNOWN"


def check_power():
    """Inspect the power jack and port enumeration without sending motor commands."""
    with initialization_deadline(30, ["Build HATの電源診断・接続待ち"]):
        from buildhat import Hat
        from buildhat.devices import Device
        hat = Hat()
        voltage = read_input_voltage(Device._instance)
        devices = hat.get()
    LOGGER.info("HAT_POWER: 入力電圧=%.2fV（丸い電源端子） / モーターは動かしません。", voltage)
    if voltage < 7.2:
        LOGGER.warning("8V電源の公称範囲より低い値です。電源アダプターの出力・通電・端子の接触を確認してください。")
    elif voltage > 8.8:
        LOGGER.warning("8V電源の公称範囲より高い値です。使用電源がBuild HATの仕様に適合するか確認してください。")
    else:
        LOGGER.info("入力電圧は8V±10%%の範囲です。この値だけでは駆動中の電圧低下や電流供給能力は確認できません。")
    for port, device in devices.items():
        LOGGER.info("HAT_PORT: %s / connected=%s / typeid=%s / %s", port, device["connected"],
                    device["typeid"], device["description"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=str(Path(__file__).resolve().parents[1] / "config.ini"))
    parser.add_argument("--port", choices=("A", "B", "C", "D"), help="省略時はlock.motor_port（B）")
    parser.add_argument("--speed", type=float, help="省略時はlock.speed")
    parser.add_argument("--locked-deg", type=float, help="施錠時のエンコーダー絶対角度")
    parser.add_argument("--unlocked-deg", type=float, help="解錠時のエンコーダー絶対角度")
    parser.add_argument("--rst-pin", type=int, default=22, help="RC522 RSTの物理ピン番号（既定22）")
    parser.add_argument("--test-motor", action="store_true", help="カードリーダーを使わず、少し動かして開始位置へ戻す")
    parser.add_argument("--motor-only", action="store_true", help="カードなしで、実行ごとに解錠0°・施錠60°を切り替える")
    parser.add_argument("--state-file", default=str(Path(__file__).resolve().parents[1] / "data" / "lock_motor_state.json"),
                        help="--motor-only の施錠位置と前回状態の保存先")
    parser.add_argument("--test-deg", type=float, default=15, help="単体確認の回転量。既定15°、符号で方向指定（最大30°）")
    parser.add_argument("--check-power", action="store_true", help="モーターを動かさずBuild HATの入力電圧・接続状態を表示")
    args = parser.parse_args(argv)
    if sum((args.check_power, args.test_motor, args.motor_only)) > 1:
        parser.error("choose --check-power, --test-motor or --motor-only")
    if args.motor_only and (args.locked_deg is not None or args.unlocked_deg is not None):
        parser.error("--motor-only uses fixed absolute angles: locked=60, unlocked=0")
    if not math.isfinite(args.test_deg) or not 0 < abs(args.test_deg) <= 30:
        parser.error("test-deg must be finite, nonzero, and within -30..30")
    if args.rst_pin not in (7, 11, 12, 13, 15, 16, 18, 22, 29, 31, 32, 33, 35, 36, 37, 38, 40):
        parser.error("rst-pin must be a physical GPIO pin, excluding SPI/UART/power pins")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    stop = threading.Event()
    previous_handler = signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        config = load_config(args.config)
        if args.check_power:
            check_power()
            return 0
        port = args.port or config.get("lock", "motor_port")
        speed = args.speed if args.speed is not None else config.raw.getfloat("lock", "speed")
        if args.motor_only:
            from .lock_motor import toggle_motor
            toggle_motor(port, speed, config.raw.getfloat("wheel", "position_tol_deg"),
                         config.raw.getfloat("lock", "move_timeout_s"), args.state_file, stop)
            return 0
        locked = args.locked_deg if args.locked_deg is not None else config.raw.getfloat("lock", "locked_deg")
        unlocked = args.unlocked_deg if args.unlocked_deg is not None else config.raw.getfloat("lock", "unlocked_deg")
        tolerance = config.raw.getfloat("wheel", "position_tol_deg")
        timeout = config.raw.getfloat("lock", "move_timeout_s")
        debounce = config.raw.getfloat("lock", "tag_debounce_s")
        if (not all(math.isfinite(value) for value in (speed, locked, unlocked, tolerance, timeout, debounce))
                or not 0 < speed <= 100 or tolerance <= 0 or timeout <= 0 or debounce < 0
                or abs(shortest_angle_delta(locked, unlocked)) <= 2 * tolerance):
            raise ValueError("速度・角度・許容誤差・タイムアウト・連続読取間隔の設定が不正です。")
        registered = [[int(value) for value in uid.split(",")] for uid in config.get("lock", "tag_uids").split(";")]
        tags = TagFilter(registered, debounce)
        with ExitStack() as stack:
            if args.test_motor:
                motor = LegoMotorDriver(port, speed)
                stack.callback(motor.close)
                origin = motor.absolute_deg()
                target = (origin + args.test_deg + 180) % 360 - 180
                LOGGER.info("ロックモーター単体確認: ポート%s / %.1f° → %.1f° → %.1f° / カードリーダーは起動しません。",
                            port, origin, target, origin)
                move_to_absolute(motor, target, tolerance, timeout, stop_event=stop)
                move_to_absolute(motor, origin, tolerance, timeout, stop_event=stop)
                LOGGER.info("ロックモーター単体確認完了: 開始位置へ戻りました。実測%.1f°", motor.absolute_deg())
                return 0
            reader = TagReader(open_reader(rst_pin=args.rst_pin))
            stack.callback(reader.close)
            motor = LegoMotorDriver(port, speed)
            stack.callback(motor.close)
            angle = motor.absolute_deg()
            if not math.isfinite(angle):
                raise RuntimeError("モーターの絶対角度を読み取れません。")
            state = initial_state(angle, locked, unlocked, tolerance)
            LOGGER.info("カード→ロック: ポート%s / 施錠%.1f° / 解錠%.1f° / 速度%.1f / RST=物理%d番",
                        port, locked, unlocked, speed, args.rst_pin)
            LOGGER.info("現在: %s / 実測%.1f°。起動時は移動しません。", state, angle)
            if state == "UNKNOWN":
                LOGGER.info("どちらの端位置でもないため、最初の有効カードで施錠位置へ動かします。")
            release_s = max(1.0, debounce)
            LOGGER.info("登録済みカードをかざしてください。再操作は%.1f秒以上離してから。Ctrl+Cで停止。", release_s)
            while not stop.is_set():
                uid = reader.poll_new(release_s=release_s)
                if uid is not None:
                    now = time.monotonic()
                    if not tags.accept(uid, now):
                        LOGGER.info("CARD_IGNORED: %s / 未登録または連続読取間隔内", uid)
                    else:
                        target_state = "OPEN" if state == "LOCKED" else "LOCKED"
                        target = unlocked if target_state == "OPEN" else locked
                        LOGGER.info("CARD: %s / %s → %s / 目標%.1f°", uid, state, target_state, target)
                        move_to_absolute(motor, target, tolerance, timeout, stop_event=stop)
                        state = target_state
                        LOGGER.info("LOCK_DONE: %s / 実測%.1f°", state, motor.absolute_deg())
                stop.wait(.1)
    except (KeyboardInterrupt, InterruptedError):
        LOGGER.info("停止しました。")
    except Exception as exc:
        LOGGER.error("%sを停止しました: %s", "モーター制御" if args.motor_only else "カード連動", exc)
        return 2
    finally:
        signal.signal(signal.SIGTERM, previous_handler)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
