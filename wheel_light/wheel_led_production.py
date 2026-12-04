
import argparse
import fcntl
from pathlib import Path
import RPi.GPIO as GPIO
import time

# ==========================================
# 観覧車 LED制御プログラム（本番用：演出の繰り返し）
# Raspberry Pi 4 + 74HC595 × 2
#
# カラーLED：16系統
# 白色LED：PWMによるフェードイン・フェードアウト
# ==========================================

# GPIO番号（BCM）
DATA_PIN = 6        # 物理31
CLOCK_PIN = 27      # 物理13
LATCH_PIN = 13      # 物理33
WHITE_LED_PIN = 18  # 物理12

# 観覧車の8か所（各2系統）
LED = [
    [0, 1],
    [2, 3],
    [4, 5],
    [6, 7],
    [8, 9],
    [10, 11],
    [12, 13],
    [14, 15]
]

# 色別ビットパターン
RED = 0x1111
GREEN = 0x2222
YELLOW = 0x4444
BLUE = 0x8888

pwm = None


# ==========================================
# 16ビットデータ送信
# ==========================================

def sendData(value, white_on=None):

    GPIO.output(LATCH_PIN, GPIO.LOW)

    for i in range(15, -1, -1):

        bit = (value >> i) & 1

        GPIO.output(DATA_PIN, bit)

        GPIO.output(CLOCK_PIN, GPIO.HIGH)
        time.sleep(0.0005)
        GPIO.output(CLOCK_PIN, GPIO.LOW)

    if white_on is None:
        GPIO.output(LATCH_PIN, GPIO.HIGH)
    else:
        # データ転送完了後、カラーLEDの反映と白色LEDの切り替えをまとめて行う。
        GPIO.output(
            [LATCH_PIN, WHITE_LED_PIN],
            [GPIO.HIGH, GPIO.HIGH if white_on else GPIO.LOW],
        )


# ==========================================
# 白色LED PWM制御
# ==========================================

def setWhiteBrightness(brightness):

    brightness = max(0, min(255, brightness))
    duty = brightness / 255 * 100

    pwm.ChangeDutyCycle(duty)


# ① 白色LEDフェードイン
def whiteFadeIn():

    print("白色LED フェードイン")

    for i in range(0, 256, 5):
        setWhiteBrightness(i)
        time.sleep(0.005)

    setWhiteBrightness(128)


# ⑨ 白色LEDフェードアウト
def whiteFadeOut():

    print("白色LED フェードアウト")

    for i in range(255, -1, -5):
        setWhiteBrightness(i)
        time.sleep(0.005)

    setWhiteBrightness(0)


# ==========================================
# ② 回転チェイス
# ==========================================

def rotation():

    print("回転チェイス")

    for repeat in range(5):

        for i in range(8):

            a = LED[i][0]
            b = LED[i][1]

            value = (1 << a) | (1 << b)

            sendData(value)
            time.sleep(0.15)


# ==========================================
# ③ 対向点灯
# ==========================================

def opposite():

    print("対向点灯")

    for repeat in range(5):

        for i in range(4):

            a = LED[i][0]
            b = LED[i][1]

            c = LED[i + 4][0]
            d = LED[i + 4][1]

            value = (
                (1 << a) |
                (1 << b) |
                (1 << c) |
                (1 << d)
            )

            sendData(value)
            time.sleep(0.2)


# ==========================================
# ④ 残像点灯
# ==========================================

def trail():

    print("残像点灯")

    for repeat in range(5):

        for i in range(8):

            value = 0

            for j in range(3):

                index = (i - j + 8) % 8

                a = LED[index][0]
                b = LED[index][1]

                value |= (1 << a) | (1 << b)

            sendData(value)
            time.sleep(0.12)


# ==========================================
# ⑤ 奇数・偶数交互点灯
# ==========================================

def alternate():

    print("奇数・偶数交互点灯")

    for i in range(10):

        value = 0

        for j in range(8):

            if j % 2 == i % 2:

                a = LED[j][0]
                b = LED[j][1]

                value |= (1 << a) | (1 << b)

        sendData(value)
        time.sleep(0.25)


# ==========================================
# ⑥ 色別点滅
# ==========================================

def colorBlink():

    print("色別点滅")

    colors = [
        RED,
        GREEN,
        YELLOW,
        BLUE
    ]

    for repeat in range(3):

        for color in colors:

            sendData(color)
            time.sleep(0.3)

            sendData(0)
            time.sleep(0.1)


# ==========================================
# ⑦ 2色交互点灯
# ==========================================

def colorAlternate():

    print("2色交互点灯")

    for i in range(10):

        sendData(RED | YELLOW)
        time.sleep(0.2)

        sendData(GREEN | BLUE)
        time.sleep(0.2)


# ==========================================
# 初期設定
# ==========================================

def setup():

    global pwm

    GPIO.setwarnings(False)
    GPIO.setmode(GPIO.BCM)

    GPIO.setup(DATA_PIN, GPIO.OUT, initial=GPIO.LOW)
    GPIO.setup(CLOCK_PIN, GPIO.OUT, initial=GPIO.LOW)
    GPIO.setup(LATCH_PIN, GPIO.OUT, initial=GPIO.LOW)
    GPIO.setup(WHITE_LED_PIN, GPIO.OUT, initial=GPIO.LOW)

    GPIO.output(DATA_PIN, GPIO.LOW)
    GPIO.output(CLOCK_PIN, GPIO.LOW)
    GPIO.output(LATCH_PIN, GPIO.LOW)

    pwm = GPIO.PWM(WHITE_LED_PIN, 1000)
    pwm.start(0)

    sendData(0)


# ==========================================
# メインループ
# ==========================================

def loop():

    # 白色LEDをフェードインし、カラーLEDの演出中は最大輝度を維持する。
    whiteFadeIn()
    setWhiteBrightness(255)

    rotation()
    opposite()
    trail()
    alternate()
    colorBlink()
    colorAlternate()

    print("カラーLED 全点灯")
    sendData(0xFFFF)
    time.sleep(2)

    sendData(0)
    whiteFadeOut()

    print("1秒待機")
    time.sleep(1)


# ==========================================
# プログラム実行
# ==========================================

if __name__ == "__main__":

    parser = argparse.ArgumentParser(description="本番用：白色LEDのフェード、回転チェイス、対向点灯、残像点灯などの演出を繰り返します。")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--off", action="store_true", help="全系統へ消灯信号を送り、GPIO出力を保持して終了")
    mode.add_argument("--on", action="store_true", help="白色LEDを含む全系統を連続点灯（Ctrl+Cで消灯して終了）")
    mode.add_argument("--rotation", action="store_true", help="回転チェイスのみを繰り返す（白色LEDは常時点灯、Ctrl+Cで終了）")
    mode.add_argument("--white-only", action="store_true", help="実機で確認・保存した設定で白色だけを全点灯（Ctrl+Cで終了）")
    parser.add_argument("--color-data-pin", type=int, choices=(11, 31), default=31,
                        help="カラーLED DATAの物理ピン番号（Build HAT併用時は31）")
    parser.add_argument("--color-latch-pin", type=int, choices=(15, 33), default=33,
                        help="カラーLED LATCHの物理ピン番号（Build HAT併用時は33）")
    args = parser.parse_args()
    DATA_PIN = {11: 17, 31: 6}[args.color_data_pin]
    LATCH_PIN = {15: 22, 33: 13}[args.color_latch_pin]

    white_only = None
    if args.white_only:
        if __package__:
            from .core.white_lighting import load_white_profile
        else:
            from core.white_lighting import load_white_profile
        white_only = load_white_profile()
        if white_only is None:
            parser.error('白色単独の設定が未確認です。先に /home/sozo で '
                         'python3 -m wheel_light.tools.white_only_check --calibrate を実行してください。')

    # デバッグ用と本番用が同じGPIOを同時に操作するのを防ぐ。
    gpio_lock = Path(__file__).resolve().with_name(".wheel_led_gpio.lock").open("a")
    try:
        fcntl.flock(gpio_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("別のLEDプログラムが実行中です。そのターミナルでCtrl+Cを押してから起動してください。")

    try:
        setup()

        if args.off:
            print("白色LED・カラーLED全16系統へ消灯信号を送信しました（GPIO出力を保持）。")
        elif args.white_only:
            setWhiteBrightness(white_only.white)
            sendData(white_only.value)
            print("保存設定で白色単独点灯を指示: 0x%04X / WHITE指示%d。Ctrl+Cで終了します。" %
                  (white_only.value, white_only.white))
            while True:
                time.sleep(1)
        elif args.on:
            sendData(0xFFFF)
            setWhiteBrightness(255)
            print("全系統へ点灯信号を送信しました。Ctrl+Cで消灯して終了します。")
            while True:
                time.sleep(1)
        elif args.rotation:
            setWhiteBrightness(255)
            print("回転チェイスのみ開始（白色LEDは常時点灯）。Ctrl+Cで消灯して終了します。")

            while True:
                rotation()
        else:
            print("本番用の観覧車LED演出開始。Ctrl+Cで消灯して終了します。")

            while True:
                loop()

    except KeyboardInterrupt:
        print("\nプログラム終了")

    finally:
        if pwm is not None:
            pwm.ChangeDutyCycle(0)
            pwm.stop()

        GPIO.output(WHITE_LED_PIN, GPIO.LOW)
        sendData(0)
        # Retain the off outputs after --off or after interrupting --on.
        if not (args.off or args.on):
            GPIO.cleanup()
