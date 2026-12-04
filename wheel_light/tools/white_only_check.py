"""元の演出の出力値から白色単独点灯の設定を確認・保存・再生する。"""
import argparse
import logging
import math
import signal
import threading

from ..drivers.white_led import WhiteLedController
from ..core.white_lighting import (
    DEFAULT_WHITE_PROFILE, WHITE_ONLY_CANDIDATES, WhiteOnlyPattern,
    load_white_profile, save_white_profile,
)


def show_reference(white, stop):
    """Replay the reference fade-in and two turns of its eight-position chase."""
    logging.info('参考演出: 元プログラムの白色フェードイン→回転チェイス。カラーも点灯します。')
    white.setWhiteBrightness(0)
    white.color_io.send_value(0)
    for brightness in range(0, 256, 5):
        if stop.is_set():
            return
        white.setWhiteBrightness(brightness)
        stop.wait(.005)
    white.setWhiteBrightness(128)
    white.setWhiteBrightness(255)
    for _ in range(2):
        for position in range(8):
            if stop.is_set():
                return
            white.color_io.send_value(3 << (position * 2))
            stop.wait(.15)


def calibrate(white, stop, profile_path, read_answer=None):
    """Save only a value the operator has confirmed lights ALL white and NO color."""
    if read_answer is None:
        read_answer = input
    show_reference(white, stop)
    logging.info('次に元の色別・2色交互点灯と同じ値を保持します。全白色ON・全カラーOFFかを確認してください。')
    # Both levels are checked: transistor polarity cannot be inferred from its name alone.
    for level in (255, 0):
        for value in (0,) + WHITE_ONLY_CANDIDATES:
            while not stop.is_set():
                # The original chase holds WHITE steady while changing the register.
                white.setWhiteBrightness(level)
                white.color_io.send_value(value)
                logging.info('確認中: 0x%04X / WHITE指示%d', value, level)
                answer = read_answer('全系統の白色だけ点灯なら w、次へ n、参考演出を再生 r、終了 q > ').strip().lower()
                if stop.is_set() or answer == 'q':
                    return False
                if answer == 'w':
                    save_white_profile(WhiteOnlyPattern(value, level), profile_path)
                    logging.info('実機で確認された設定を保存しました: %s / 0x%04X / WHITE指示%d',
                                 profile_path, value, level)
                    return True
                if answer == 'n':
                    break
                if answer == 'r':
                    show_reference(white, stop)
    logging.warning('白色単独になる設定は確認できませんでした。保存設定は変更していません。')
    return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds', type=float, default=10,
                        help='白色LEDに点灯を指示する秒数（既定10）')
    parser.add_argument('--calibrate', action='store_true',
                        help='元の演出に基づく候補を目視確認し、白色全点灯・カラー全消灯の設定を保存する')
    parser.add_argument('--profile', default=str(DEFAULT_WHITE_PROFILE),
                        help='白色単独点灯の保存先・読込先')
    args = parser.parse_args(argv)
    if not math.isfinite(args.seconds) or args.seconds <= 0:
        parser.error('seconds must be positive and finite')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    stop = threading.Event()
    def terminate(*_):
        stop.set()
        if args.calibrate:
            # Interrupt input() too so termination still switches the LEDs off.
            raise KeyboardInterrupt

    previous_handler = signal.signal(signal.SIGTERM, terminate)
    white = None
    try:
        pattern = None if args.calibrate else load_white_profile(args.profile)
        # The combined setup clears any color outputs retained by a previous run.
        # Physical pins: DATA=31, CLOCK=13, LATCH=33, WHITE=12.
        white = WhiteLedController(color_pins=(31, 33))
        white.color_io.send_value(0)
        logging.info('カメラ・カードリーダー・モーター・インジケーターは起動しません。')
        if args.calibrate:
            return 0 if calibrate(white, stop, args.profile) else 1
        if pattern is None:
            pattern = WhiteOnlyPattern(0, 255)
            logging.info('保存設定なし: 全16系統へ0を送ります。白色単独が未確認の場合は --calibrate を使用してください。')
        if not stop.is_set():
            white.setWhiteBrightness(pattern.white)
            white.color_io.send_value(pattern.value)
            logging.info('白色単独点灯の指示: 0x%04X / 物理12番（GPIO18）の指示%d / %.1f秒。発光を目視してください。',
                         pattern.value, pattern.white, args.seconds)
            stop.wait(args.seconds)
    except KeyboardInterrupt:
        logging.info('確認を中断しました。')
    except EOFError:
        logging.info('入力が終了したため中断しました。設定は保存していません。')
        return 1
    except Exception as exc:
        logging.error('白色LEDの確認を停止しました: %s', exc)
        return 2
    finally:
        try:
            if white is not None:
                white.close()
                logging.info('白色・カラーLEDへ消灯指示を送り、終了しました。')
        finally:
            signal.signal(signal.SIGTERM, previous_handler)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
