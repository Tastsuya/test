#!/usr/bin/env python3
"""ポートBだけを開始位置から45°動かし、元へ戻す試運転。"""
import argparse
from contextlib import ExitStack
import logging
import math
import signal
import threading

from ..drivers.motor import LegoMotorDriver, move_to_absolute, shortest_angle_delta

LOGGER = logging.getLogger(__name__)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cycles", type=int, default=3, help="往復回数（既定3、0ならCtrl+Cまで）")
    parser.add_argument("--speed", type=float, default=10, help="速度（1〜100、既定10）")
    parser.add_argument("--pause", type=float, default=1.0, help="各位置での停止秒数（既定1）")
    parser.add_argument("--reverse", action="store_true", help="最初の回転を逆方向（−45°）にする")
    parser.add_argument("--check-power", action="store_true", help="入力電圧とポートBの角度だけ確認し、回転しない")
    args = parser.parse_args(argv)
    if args.cycles < 0:
        parser.error("cycles must be nonnegative")
    if not math.isfinite(args.speed) or not 1 <= args.speed <= 100:
        parser.error("speed must be in 1..100")
    if not math.isfinite(args.pause) or args.pause < 0:
        parser.error("pause must be nonnegative and finite")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    stop = threading.Event()
    previous_handler = signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        with ExitStack() as stack:
            motor = LegoMotorDriver("B", args.speed)
            stack.callback(motor.close)
            voltage = motor.input_voltage()
            LOGGER.info("HAT_POWER: 外部駆動電源の入力電圧=%.2fV（丸い電源端子）", voltage)
            origin = motor.absolute_deg()
            if not math.isfinite(origin):
                raise RuntimeError("開始位置のエンコーダー値が不正です。")
            LOGGER.info("ポートB: エンコーダー絶対角度=%.1f°", origin)
            if not math.isfinite(voltage) or not 7.2 <= voltage <= 8.8:
                raise RuntimeError(
                    "外部駆動電源が8V±10%の範囲外です。Build HATの丸い電源端子への給電を確認してください。"
                    "PiのUSB給電だけでも角度は読めますが、モーター駆動には外部電源が必要です。回転指示は出していません。")
            if args.check_power:
                LOGGER.info("電源・角度の確認完了。回転指示は出していません。電圧が正常でも駆動中の電源能力は未確認です。")
                return 0
            delta = -45.0 if args.reverse else 45.0
            target = (origin + delta + 180.0) % 360.0 - 180.0
            LOGGER.info("ポートB試運転: 開始位置を0°として0° → %+.0f° → 0° / 速度%s / 停止%.1f秒 / Ctrl+Cで停止",
                        delta, args.speed, args.pause)
            count = 0
            while not stop.is_set() and (args.cycles == 0 or count < args.cycles):
                for angle, relative in ((target, delta), (origin, 0.0)):
                    if stop.is_set():
                        raise InterruptedError("試運転を中断しました。")
                    move_to_absolute(motor, angle, tolerance=3.0, timeout=10.0, stop_event=stop)
                    LOGGER.info("%d往復目: 目標%+.1f° / 実測%+.1f°（開始位置との差）",
                                count + 1, relative, shortest_angle_delta(motor.absolute_deg(), origin))
                    if stop.wait(args.pause):
                        raise InterruptedError("試運転を中断しました。")
                count += 1
            if not stop.is_set():
                LOGGER.info("試運転完了: %d往復。開始位置へ戻りました。", count)
    except (KeyboardInterrupt, InterruptedError):
        LOGGER.info("試運転を中断しました。その場で停止します。")
    except Exception as exc:
        LOGGER.error("試運転を停止しました: %s", exc)
        return 2
    finally:
        signal.signal(signal.SIGTERM, previous_handler)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
