
import argparse
import fcntl
from pathlib import Path
import RPi.GPIO as GPIO
import time

# ==========================================
# 観覧車 LED制御プログラム（デバッグ用：全LEDの同時点滅）
# 本番用の演出は wheel_led_production.py を実行してください。
# Raspberry Pi 4 + 74HC595 × 2
#
# カラーLED：16系統
# 白色LED：点滅時はGPIOで直接ON/OFF、連続点灯時はPWM制御
# ==========================================

# GPIO番号（BCM）
DATA_PIN = 17       # 物理11
CLOCK_PIN = 27      # 物理13
LATCH_PIN = 22      # 物理15
WHITE_LED_PIN = 18  # 物理12

# 点灯・消灯それぞれの時間（秒）
BLINK_INTERVAL = 0.5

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

    setWhiteBrightness(255)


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

def setup(enable_white_pwm=True):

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

    if enable_white_pwm:
        pwm = GPIO.PWM(WHITE_LED_PIN, 1000)
        pwm.start(0)

    sendData(0)


# ==========================================
# メインループ
# ==========================================

def loop():

    # カラーLED全16系統と白色LEDを同時に点灯
    sendData(0xFFFF, white_on=True)
    time.sleep(BLINK_INTERVAL)

    # 全LEDを同時に消灯
    sendData(0, white_on=False)
    time.sleep(BLINK_INTERVAL)


# ==========================================
# プログラム実行
# ==========================================

if __name__ == "__main__":

    parser = argparse.ArgumentParser(description="デバッグ用：カラーLED全16系統と白色LEDを同時に点滅させます。")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--off", action="store_true", help="全系統へ消灯信号を送り、GPIO出力を保持して終了")
    mode.add_argument("--on", action="store_true", help="白色LEDを含む全系統を連続点灯（Ctrl+Cで消灯して終了）")
    args = parser.parse_args()

    # デバッグ用と本番用が同じGPIOを同時に操作するのを防ぐ。
    gpio_lock = Path(__file__).resolve().with_name(".wheel_led_gpio.lock").open("a")
    try:
        fcntl.flock(gpio_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("別のLEDプログラムが実行中です。そのターミナルでCtrl+Cを押してから起動してください。")

    try:
        # 点滅時はPWMを使わず、ラッチ信号と白色LEDを同じ呼び出しで切り替える。
        setup(enable_white_pwm=args.on)

        if args.off:
            print("白色LED・カラーLED全16系統へ消灯信号を送信しました（GPIO出力を保持）。")
        elif args.on:
            sendData(0xFFFF)
            setWhiteBrightness(255)
            print("全系統へ点灯信号を送信しました。Ctrl+Cで消灯して終了します。")
            while True:
                time.sleep(1)
        else:
            print("デバッグ用：全LED（白色を含む）の点滅開始。Ctrl+Cで消灯して終了します。")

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
