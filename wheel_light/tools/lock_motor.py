"""Persist a motor-only lock toggle between separate program executions."""
from contextlib import ExitStack
import fcntl
import json
import logging
import math
import os
from pathlib import Path
import tempfile

from ..drivers.motor import LegoMotorDriver, move_to_absolute

LOGGER = logging.getLogger(__name__)
LOCKED_DEG = 60
UNLOCKED_DEG = 0


def save_state(path, state):
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def toggle_motor(port, speed, tolerance, timeout, state_file, stop):
    """Toggle between unlocked at 0 degrees and locked at 60 degrees.

    Save the initial state before moving, and advance the toggle only after confirmed
    arrival. A failed/interrupted run therefore retries the same endpoint.
    Movement stops after at most one second, including final corrections.
    """
    if (not all(math.isfinite(value) for value in (speed, tolerance, timeout))
            or not 0 < speed <= 100 or not 0 < tolerance < 20 or timeout <= 0):
        raise ValueError("速度・許容誤差・タイムアウトの設定が不正です。")
    timeout = min(timeout, 1.0)
    path = Path(state_file).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(path.name + ".lock").open("a") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("同じロックのモーター制御が既に実行中です。") from exc
        state = None
        if path.exists():
            with path.open(encoding="utf-8") as handle:
                state = json.load(handle)
            if (not isinstance(state, dict) or state.get("version") != 1
                    or state.get("port") != port or state.get("state") not in ("LOCKED", "OPEN")
                    or type(state.get("locked_deg")) not in (int, float)
                    or not math.isfinite(state["locked_deg"])
                    or not -180 <= state["locked_deg"] < 180):
                raise ValueError("ロックの保存状態が不正、または保存されたポートと設定が異なります。")
        if stop.is_set():
            raise InterruptedError("モーター制御を中断しました。")
        with ExitStack() as stack:
            motor = LegoMotorDriver(port, speed)
            stack.callback(motor.close)
            if state is None:
                state = {"version": 1, "port": port, "locked_deg": LOCKED_DEG,
                         "state": "LOCKED"}
                save_state(path, state)
            # Older files stored a starting position; always use the fixed angle.
            state["locked_deg"] = LOCKED_DEG
            target_state = "OPEN" if state["state"] == "LOCKED" else "LOCKED"
            target = UNLOCKED_DEG if target_state == "OPEN" else LOCKED_DEG
            LOGGER.info("カードなし: ポート%s / %s / 目標%.1f° / 速度%s / 最大%.1f秒", port,
                        "解錠（0°）" if target_state == "OPEN" else "施錠（60°）", target, speed, timeout)
            move_to_absolute(motor, target, tolerance, timeout, stop_event=stop)
            if stop.is_set():
                raise InterruptedError("モーター制御を中断しました。")
            save_state(path, {**state, "state": target_state})
            LOGGER.info("LOCK_DONE: %s / 実測%.1f° / 状態保存=%s", target_state, motor.absolute_deg(), path)
