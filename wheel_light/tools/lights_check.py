"""照明とインジケーターの全点灯・睡眠警告を確認し、指定秒数後に消灯する。"""
import argparse
from contextlib import ExitStack
import logging
import math
import signal
import threading
import time

from ..drivers.color_led import ColorLedController
from ..drivers.indicator import IndicatorLeds
from ..drivers.white_led import WhiteLedController


def wait_phase(stop, colors, seconds):
    deadline = time.monotonic() + seconds
    while not stop.is_set():
        colors.update(time.monotonic())
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        stop.wait(min(.05, remaining))


def compare_white(stop, colors, white, seconds):
    phases = (
        ('A', False, 0),
        ('B', False, 128),
        ('C', False, 255),
        ('D', True, 255),
        ('E', False, 255),
    )
    logging.info('白色LEDの比較: 各段階で白色LEDが実際に光るかを目視してください。')
    for label, color_on, brightness in phases:
        if stop.is_set():
            break
        colors.set_on(color_on)
        white.setWhiteBrightness(brightness)
        stop.wait(.05)
        logging.info('確認%s: カラー%s / 白色指示%d / %.1f秒 / WHITE読取値=%d（PWM中は変動）',
                     label, '全点灯' if color_on else '消灯', brightness, seconds,
                     white.gpio.input(white._pin))
        wait_phase(stop, colors, seconds)


def scan_white_channels(stop, colors, white, seconds):
    """Probe one shift-register output at a time; leave all lights off on exit."""
    try:
        colors.set_on(False)
        white.setWhiteBrightness(255)
        logging.info('基準状態: 16系統すべて0 / 白色255（1秒）')
        wait_phase(stop, colors, 1)
        for bit in range(16):
            if stop.is_set():
                break
            white.color_io.send_value(1 << bit)
            white.setWhiteBrightness(255)
            logging.info('CH%02d: 出力0x%04Xのみ1 / 白色255を%.1f秒。白色と他のLEDの発光を確認してください。',
                         bit + 1, 1 << bit, seconds)
            wait_phase(stop, colors, seconds)
            white.setWhiteBrightness(0)
            if not stop.is_set():
                logging.info('CH%02d: 同じ出力のまま白色指示0（1秒）。白色が消えるかを確認してください。', bit + 1)
                wait_phase(stop, colors, 1)
            white.color_io.send_value(0)
            stop.wait(.2)
    finally:
        try:
            colors.set_on(False)
        finally:
            white.setWhiteBrightness(0)


def white_combination_patterns():
    """Test for an additional enable/disable line without changing pin roles."""
    yield 'REF0', 0, '全出力0（比較用）'
    yield 'REF8', 0x0080, 'CH08だけ1（比較用）'
    for bit in range(16):
        if bit != 7:
            yield 'P%02d' % (bit + 1), 0x0080 | (1 << bit), 'CH08とCH%02dだけ1' % (bit + 1)
    for bit in range(16):
        yield 'N%02d' % (bit + 1), 0xFFFF ^ (1 << bit), 'CH%02dだけ0・ほかは1' % (bit + 1)


def check_white_combinations(stop, colors, white, seconds):
    """Present limited two-bit and inverted patterns for visual inspection."""
    try:
        colors.set_on(False)
        for label, value, description in white_combination_patterns():
            if stop.is_set():
                break
            # Blank the white control while shifting and separating observations.
            white.setWhiteBrightness(0)
            white.color_io.send_value(0)
            if stop.wait(.2):
                break
            white.color_io.send_value(value)
            white.setWhiteBrightness(255)
            logging.info('%s: 0x%04X / %s / 白色255 / %.1f秒。白色のみ点灯したら、この番号と値を記録してください。',
                         label, value, description, seconds)
            wait_phase(stop, colors, seconds)
    finally:
        try:
            white.setWhiteBrightness(0)
        finally:
            colors.set_on(False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds', type=float, default=5, help='確認する時間（秒、既定5）')
    parser.add_argument('--no-indicator', action='store_true', help='インジケーターを操作せず、カラーLEDと白色LEDだけ確認する')
    pattern = parser.add_mutually_exclusive_group()
    pattern.add_argument('--alert', action='store_true', help='wheel_led_production.pyと同じ睡眠警告の演出を確認する')
    pattern.add_argument('--rest', action='store_true', help='休憩時の固定2系統の点滅と白色255を確認する')
    pattern.add_argument('--wake-test', action='store_true', help='警告演出→カラー全16系統ON・白色255を順に確認する（各段階の時間は--seconds）')
    pattern.add_argument('--white-compare', action='store_true', help='白色0/128/255とカラー点灯・消灯の組み合わせを比較する')
    pattern.add_argument('--white-scan', action='store_true', help='16系統を1つずつ有効にし、白色LEDとの対応を確認する')
    pattern.add_argument('--white-combinations', action='store_true',
                         help='CH08と別出力、および1系統だけ0の組み合わせで、白色単独になる条件を探す')
    parser.add_argument('--rest-pair', type=int, choices=range(1, 9), default=1,
                        help='--restで点滅する組（1=1・2系統、2=3・4系統、…8=15・16系統）')
    parser.add_argument('--color-data-pin', type=int, choices=(11, 31), default=31, help='DATAの物理ピン番号（既定31）')
    parser.add_argument('--color-latch-pin', type=int, choices=(15, 33), default=33, help='LATCHの物理ピン番号（既定33）')
    args = parser.parse_args(argv)
    if not math.isfinite(args.seconds) or args.seconds <= 0:
        parser.error('seconds must be positive and finite')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    stop = threading.Event()
    previous_handler = signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        with ExitStack() as stack:
            white = WhiteLedController(color_pins=(args.color_data_pin, args.color_latch_pin))
            stack.callback(white.close)
            logging.info('照明初期化: wheel_led_production.pyと同じ順序（カラー3線→白色→PWM）')
            colors = ColorLedController(white.gpio, lock_gpio=False,
                                        data_pin=args.color_data_pin, latch_pin=args.color_latch_pin,
                                        lighting_io=white.color_io)
            stack.callback(colors.close)
            indicators = None
            if not args.no_indicator:
                indicators = IndicatorLeds(white.gpio, lock_gpio=False)
                stack.callback(indicators.close)
            if indicators is not None:
                indicators.set_remaining(4)
            if args.white_combinations:
                logging.info('白色単独になる条件の追加確認（全33段階）。カラーが点灯する段階もあります。')
                logging.info('既存の16出力と白色端子だけを使用します。カメラ・カード・モーターは起動しません。')
                check_white_combinations(stop, colors, white, args.seconds)
                return 0
            if args.white_scan:
                logging.info('出力対応の確認を開始します。CH01〜CH16はプログラム上の番号です。カメラ・カード・モーターは起動しません。')
                scan_white_channels(stop, colors, white, args.seconds)
                return 0
            if args.white_compare:
                logging.info('白色比較を開始します。カメラ・カード・モーターは起動しません。')
                compare_white(stop, colors, white, args.seconds)
                return 0
            if args.rest:
                colors.set_rest(pair_index=args.rest_pair - 1)
                white.setWhiteBrightness(255)
            elif args.alert or args.wake_test:
                colors.set_alert(white_led=white)
            else:
                colors.set_on(True)
                white.setWhiteBrightness(255)
            stop.wait(.05)  # Allow the PWM thread to apply the new duty cycle.
            logging.info('点灯指示: %s / インジケーター%s（%.1f秒）',
                         ('休憩: カラー%d・%d系統だけ点滅・白色255' %
                          (args.rest_pair * 2 - 1, args.rest_pair * 2)) if args.rest else (
                             'wheel_led_production.pyと同じ照明演出' if args.alert or args.wake_test else 'カラー16系統・白色255'),
                         '操作なし' if indicators is None else '物理16・18・22・32', args.seconds)
            logging.info('カラーLED配線: DATA=物理%d CLOCK=物理13 LATCH=物理%d',
                         args.color_data_pin, args.color_latch_pin)
            levels = [white.gpio.input(pin) for pin in
                      (colors.data, colors.clock, colors.latch, white._pin)]
            logging.info('照明出力レベル: DATA=%d CLOCK=%d LATCH=%d WHITE=%d（白色PWM中の読取値は変動します）',
                         *levels)
            if not (args.alert or args.wake_test or args.rest) and levels != [1, 0, 1, 1]:
                logging.warning('照明のGPIO読取値が指示と一致しません。点灯成功とは判定できません。')
            if indicators is not None:
                logging.info('インジケーター出力レベル（物理16・18・22・32順）: %s',
                             [white.gpio.input(pin) for pin in indicators.pins])
            logging.info('カメラ・カードリーダー・モーターは起動しません。Ctrl+Cでも消灯して終了します。')
            wait_phase(stop, colors, args.seconds)
            if args.wake_test and not stop.is_set():
                colors.set_on(True)
                white.setWhiteBrightness(255)
                stop.wait(.05)
                logging.info('起床状態へ切り替え: カラー全16系統ON（0xFFFF）・白色255を%.1f秒維持 / WHITE読取値=%d。発光を目視してください。',
                             args.seconds, white.gpio.input(white._pin))
                wait_phase(stop, colors, args.seconds)
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        logging.error('照明確認を停止しました: %s', exc)
        return 2
    finally:
        signal.signal(signal.SIGTERM, previous_handler)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
