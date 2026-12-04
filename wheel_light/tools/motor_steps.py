#!/usr/bin/env python3
"""Move only the motor in 15-degree steps; default: 24 steps, one full turn."""
import argparse
from contextlib import ExitStack
import logging
import math
from pathlib import Path
import queue
import signal
import threading

from ..core.config import load_config
from ..drivers.motor import LegoMotorDriver
from ..drivers.wheel import WheelController

LOGGER = logging.getLogger(__name__)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=str(Path(__file__).resolve().parents[1] / "config.ini"))
    parser.add_argument("--port", choices=("A", "B", "C", "D"), default="A")
    parser.add_argument("--speed", type=float, default=10)
    parser.add_argument("--pause", type=float, default=1.0, help="pause in seconds after each step")
    parser.add_argument("--steps", type=int, default=24, help="number of steps; 0 runs until Ctrl+C")
    args = parser.parse_args(argv)
    if args.steps < 0 or not math.isfinite(args.pause) or args.pause < 0:
        parser.error("steps and pause must be nonnegative")
    if not math.isfinite(args.speed) or not 0 < args.speed <= 100:
        parser.error("speed must be in 0..100")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    stop = threading.Event()
    previous_handler = signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        config = load_config(args.config)
        with ExitStack() as stack:
            motor = LegoMotorDriver(args.port, args.speed)
            stack.callback(motor.close)
            wheel = WheelController(
                motor, queue.Queue(), gear_ratio=config.raw.getfloat("wheel", "gear_ratio"),
                tolerance=config.raw.getfloat("wheel", "position_tol_deg"),
                timeout=config.raw.getfloat("wheel", "move_timeout_s"))
            stack.callback(wheel.close)
            LOGGER.info("モーターのみ: ポート%s / 15°刻み / 停止時間%.1f秒 / Ctrl+Cで停止", args.port, args.pause)
            count = 0
            while not stop.is_set() and (args.steps == 0 or count < args.steps):
                phase = (count + 1) % 48
                target = 15.0 * (phase if phase <= 24 else 48 - phase)
                wheel.move_to_position(target)
                while not wheel.wait_until_idle(0.05):
                    if stop.is_set():
                        break
                if stop.is_set():
                    break
                if wheel.error:
                    raise RuntimeError(wheel.error)
                count += 1
                LOGGER.info("%d回目: 目標%.1f° / 実測%.1f°", count, target, wheel.position_deg)
                if args.steps and count == args.steps:
                    break
                stop.wait(args.pause)
            LOGGER.info("停止します。")
    except KeyboardInterrupt:
        LOGGER.info("中断しました。モーターを停止します。")
    except Exception as exc:
        LOGGER.error("モーターを停止しました: %s", exc)
        return 2
    finally:
        signal.signal(signal.SIGTERM, previous_handler)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
