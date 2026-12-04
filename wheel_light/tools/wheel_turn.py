#!/usr/bin/env python3
"""観覧車を実行ごとに0°と90°の間で片道だけ動かす。"""
import argparse
from contextlib import ExitStack
import fcntl
import json
import logging
import math
from pathlib import Path
import queue
import signal
import sys
import threading

# VS Codeの「Pythonファイルを実行」と -m の両方から起動できるようにする。
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from wheel_light.core.config import load_config
from wheel_light.drivers.motor import LegoMotorDriver
from wheel_light.drivers.wheel import WheelController
from wheel_light.tools.lock_motor import save_state

LOGGER = logging.getLogger(__name__)
TURN_DEG = 90.0
DEFAULT_STATE_FILE = Path(__file__).resolve().parents[1] / "data" / "wheel_turn_state.json"


def load_state(path, port, gear_ratio):
    if not path.exists():
        return {"version": 2, "port": port, "gear_ratio": gear_ratio,
                "turn_deg": TURN_DEG, "position_deg": 0.0, "target_deg": TURN_DEG}
    with path.open(encoding="utf-8") as handle:
        state = json.load(handle)
    legacy = isinstance(state, dict) and state.get("version") == 1
    span = 90.0 if legacy else state.get("turn_deg") if isinstance(state, dict) else None
    if (not isinstance(state, dict) or state.get("version") not in (1, 2)
            or type(span) not in (int, float) or span not in (90, 180)
            or state.get("port") != port or state.get("gear_ratio") != gear_ratio
            or type(state.get("position_deg")) not in (int, float)
            or not math.isfinite(state["position_deg"])
            or not 0 <= state["position_deg"] <= span
            or type(state.get("target_deg")) not in (int, float)
            or state["target_deg"] not in (0, span)):
        raise ValueError("観覧車の保存状態が不正、またはポート・ギア比が保存時と異なります。")
    if span != TURN_DEG:
        # Rebase at the current physical position when the travel angle changes,
        # preserving the direction scheduled by the previous state.
        forward = state["target_deg"] == span
        state = {**state, "version": 2, "turn_deg": TURN_DEG,
                 "position_deg": 0.0 if forward else TURN_DEG,
                 "target_deg": TURN_DEG if forward else 0.0}
        LOGGER.info("%.0f°設定から%.0f°設定へ切替。現在位置を新しい端点として、次は%s%.0f°回転します。",
                    span, TURN_DEG, "正方向へ" if forward else "逆方向へ", TURN_DEG)
    elif legacy:
        state = {**state, "version": 2, "turn_deg": TURN_DEG}
    return state


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=str(Path(__file__).resolve().parents[1] / "config.ini"))
    parser.add_argument("--speed", type=float, default=5, help="回転速度（1〜100、既定5）")
    parser.add_argument("--once", action="store_true", help="互換用。指定の有無によらず片道だけ動いて終了")
    parser.add_argument("--state-file", default=str(DEFAULT_STATE_FILE), help="前回位置と次の目標の保存先")
    parser.add_argument("--check-power", action="store_true", help="回転せず、Build HATの入力電圧と接続ポートを確認")
    args = parser.parse_args(argv)
    if args.speed is not None and (not math.isfinite(args.speed) or not 0 < args.speed <= 100):
        parser.error("speed must be positive and at most 100")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    stop = threading.Event()
    previous_handler = signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        if args.check_power:
            from wheel_light.tools.card_lock import check_power
            check_power()
            return 0
        config = load_config(args.config)
        port = config.raw.get("wheel", "motor_port")
        gear_ratio = config.raw.getfloat("wheel", "gear_ratio")
        speed = args.speed
        with ExitStack() as stack:
            path = Path(args.state_file).expanduser().resolve()
            path.parent.mkdir(parents=True, exist_ok=True)
            guard = stack.enter_context(path.with_name(path.name + ".lock").open("a"))
            try:
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError("同じ観覧車の回転プログラムが既に実行中です。") from exc
            state = load_state(path, port, gear_ratio)
            # Ensure state can be saved before sending any movement command.
            save_state(path, state)
            if stop.is_set():
                return 0
            motor = LegoMotorDriver(port, speed, power_limit=1.0)
            stack.callback(motor.close)
            wheel = WheelController(
                motor, queue.Queue(), gear_ratio=gear_ratio,
                tolerance=config.raw.getfloat("wheel", "position_tol_deg"),
                timeout=config.raw.getfloat("wheel", "move_timeout_s"),
                initial_position_deg=state["position_deg"])
            target = state["target_deg"]
            completed = False
            try:
                if stop.is_set():
                    return 0
                LOGGER.info("観覧車回転: ポート%s / 速度%s / %.1f° → %.1f° / 到達後に終了",
                            port, speed, state["position_deg"], target)
                wheel.move_to_position(target)
                while not wheel.wait_until_idle(0.05):
                    if stop.is_set():
                        break
                if stop.is_set():
                    LOGGER.info("中断しました。モーターを停止します。")
                    return 0
                if wheel.error:
                    raise RuntimeError(wheel.error)
                LOGGER.info("到達: 目標%.1f° / 実測%.1f°", target, wheel.position_deg)
                completed = True
            finally:
                wheel.close()
                # Keep the same endpoint after interruption; resume the remaining
                # distance next time rather than adding another full leg.
                position = target if completed else wheel.position_deg
                if not math.isfinite(position):
                    raise RuntimeError("観覧車の停止位置を保存できません。")
                save_state(path, {**state, "position_deg": min(TURN_DEG, max(0.0, position)),
                                  "target_deg": (0.0 if target == TURN_DEG else TURN_DEG) if completed else target})
            LOGGER.info("片道回転完了。次回は反転します。状態保存=%s", path)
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
