"""白色LEDの物理12番（GPIO18）だけを、連続HIGHとPWMで確認する。"""
import argparse
import fcntl
import logging
import math
from pathlib import Path
import signal
import threading


LED_LOCK_PATH = Path(__file__).resolve().parents[1] / '.wheel_led_gpio.lock'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds', type=float, default=4, help='各段階の確認時間（秒、既定4）')
    parser.add_argument('--phase', choices=('both', 'high', 'pwm', 'levels'), default='both',
                        help='both: 連続HIGH→PWM50%% / high: 連続HIGHのみ / pwm: PWM50%%のみ / levels: 電圧測定用LOW→HIGH→LOW')
    args = parser.parse_args(argv)
    if not math.isfinite(args.seconds) or args.seconds <= 0:
        parser.error('seconds must be positive and finite')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    stop = threading.Event()
    previous_handler = signal.signal(signal.SIGTERM, lambda *_: stop.set())
    pin, pwm, gpio = None, None, None
    try:
        with LED_LOCK_PATH.open('a') as lease:
            try:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError('別のLEDプログラムをCtrl+Cで終了してから実行してください。')
            try:
                import RPi.GPIO as gpio
                mode = gpio.getmode()
                if mode is None:
                    gpio.setmode(gpio.BCM)
                    mode = gpio.BCM
                selected_pin = 12 if mode == gpio.BOARD else 18
                gpio.setup(selected_pin, gpio.OUT, initial=gpio.LOW)
                pin = selected_pin
                logging.info('白色LED単独確認: 物理12番（GPIO18）。カラーLED・インジケーター・カメラ・モーターは操作しません。')
                if args.phase == 'levels':
                    logging.info('電圧測定モード: PWMは使いません。LED用7.4V電源を外した測定手順に従ってください。')
                    for label, level in (('L1', gpio.LOW), ('H', gpio.HIGH), ('L2', gpio.LOW)):
                        if stop.is_set():
                            break
                        gpio.output(pin, level)
                        logging.info('測定%s: GPIO18を%sで%.1f秒保持。テスターの電圧を記録してください。',
                                     label, 'HIGH（3.3V指示）' if level == gpio.HIGH else 'LOW（0V指示）',
                                     args.seconds)
                        stop.wait(args.seconds)
                if args.phase in ('both', 'high'):
                    gpio.output(pin, gpio.HIGH)
                    logging.info('確認A: 連続HIGHを%.1f秒指示 / GPIO読取値=%d。実際の発光を目視してください。',
                                 args.seconds, gpio.input(pin))
                    stop.wait(args.seconds)
                    gpio.output(pin, gpio.LOW)
                if args.phase in ('both', 'pwm') and not stop.is_set():
                    if args.phase == 'both':
                        logging.info('切り替え: 1秒間LOW')
                        stop.wait(1)
                    if not stop.is_set():
                        pwm = gpio.PWM(pin, 1000)
                        pwm.start(50)
                        logging.info('確認B: PWM50%%を%.1f秒指示。実際の発光を目視してください。', args.seconds)
                        stop.wait(args.seconds)
            finally:
                try:
                    if pwm is not None:
                        pwm.stop()
                finally:
                    if pin is not None:
                        try:
                            gpio.output(pin, gpio.LOW)
                        finally:
                            gpio.cleanup(pin)
    except KeyboardInterrupt:
        logging.info('確認を中断しました。')
    except Exception as exc:
        logging.error('白色LEDの確認を停止しました: %s', exc)
        return 2
    finally:
        signal.signal(signal.SIGTERM, previous_handler)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
