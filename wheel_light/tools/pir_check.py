#!/usr/bin/env python3
"""人感センサーのGPIO入力だけを表示する単体確認。"""
import argparse
import math
from pathlib import Path
import signal
import threading
import time

from ..core.config import load_config
from ..drivers.gpio import RealGpio


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=str(Path(__file__).resolve().parents[1] / "config.ini"))
    parser.add_argument("--pin", type=int, help="OUT接続先のBCM GPIO番号（既定は設定のpins.pir）")
    parser.add_argument("--seconds", type=float, default=0, help="測定秒数。0はCtrl+Cまで継続")
    parser.add_argument("--warmup", type=float, help="開始後の安定待ち秒数（既定は設定のpresence.warmup_s）")
    args = parser.parse_args(argv)
    if not math.isfinite(args.seconds) or args.seconds < 0:
        parser.error("seconds must be finite and nonnegative")
    config = load_config(args.config)
    pin = args.pin if args.pin is not None else config.raw.getint("pins", "pir")
    warmup = args.warmup if args.warmup is not None else config.raw.getfloat("presence", "warmup_s")
    if not 0 <= pin <= 27:
        parser.error("pin must be a BCM GPIO number in 0..27")
    if not math.isfinite(warmup) or warmup < 0:
        parser.error("warmup must be finite and nonnegative")
    stop = threading.Event()
    previous_handler = signal.signal(signal.SIGTERM, lambda *_: stop.set())
    gpio = None
    changes = 0
    high_seen = low_seen = False
    try:
        gpio = RealGpio()
        gpio.setup_in(pin)
        print(f"PIR単体確認: BCM GPIO{pin} / Ctrl+Cで終了", flush=True)
        print(f"開始後{warmup:g}秒は安定待ち。HIGHはセンサー出力で、在席の確定ではありません。", flush=True)
        start = time.monotonic()
        previous = None
        next_report = 0.0
        ready = False
        while not stop.is_set():
            elapsed = time.monotonic() - start
            if args.seconds and elapsed >= args.seconds:
                break
            current = gpio.read(pin)
            if elapsed >= warmup and not ready:
                ready = True
                print("安定待ち終了: 前を動く → 検知範囲から離れて待つ操作で変化を確認してください。", flush=True)
            if ready:
                high_seen |= current
                low_seen |= not current
            changed = previous is not None and current != previous
            if changed:
                changes += 1
            if current != previous or elapsed >= next_report:
                phase = "確認中" if ready else "安定待ち"
                level = "HIGH (1)" if current else "LOW (0)"
                print(f"{elapsed:7.1f}s [{phase}] PIR={level}" + (" / 変化" if changed else ""), flush=True)
                next_report = elapsed + 1.0
            previous = current
            remaining = max(0, args.seconds - (time.monotonic() - start)) if args.seconds else 0.1
            stop.wait(min(0.1, remaining))
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        print(f"PIR確認エラー: {exc}", flush=True)
        return 2
    finally:
        if gpio is not None:
            gpio.cleanup()
        signal.signal(signal.SIGTERM, previous_handler)
    print(f"終了: 変化{changes}回（安定待ちを含む） / 安定待ち後の観測 HIGH={int(high_seen)}, LOW={int(low_seen)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
