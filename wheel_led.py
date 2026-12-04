import RPi.GPIO as GPIO
import time

# ==========================================
# 観覧車 LED制御プログラム
# Raspberry Pi + 74HC595 × 2
#
# カラーLED：16系統
# 白色LED：PWM制御
#
# DATA  → GPIO17（物理11番）
# CLOCK → GPIO27（物理13番）
# LATCH → GPIO22（物理15番）
# PWM   → GPIO18（物理12番）
# ==========================================

# ピン設定（BCM番号）
DATA_PIN = 17
CLOCK_PIN = 27
LATCH_PIN = 22
WHITE_LED_PIN = 18

# LED番号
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

# ==========================================
# GPIO初期設定
# ==========================================

GPIO.setmode(GPIO.BCM)
GPIO.setwarnings(False)

GPIO.setup(DATA_PIN, GPIO.OUT, initial=GPIO.LOW)
GPIO.setup(CLOCK_PIN, GPIO.OUT, initial=GPIO.LOW)
GPIO.setup(LATCH_PIN, GPIO.OUT, initial=GPIO.LOW)
GPIO.setup(WHITE_LED_PIN, GPIO.OUT, initial=GPIO.LOW)

# PWM初期設定（1000Hz）
white_pwm = GPIO.PWM(WHITE_LED_PIN, 1000)
white_pwm.start(0)


# ==========================================
# 8ビットデータ送信
# ==========================================

def shift_out(value):

    for i in range(7, -1, -1):

        bit = (value >> i) & 1

        GPIO.output(DATA_PIN, bit)

        GPIO.output(CLOCK_PIN, GPIO.HIGH)
        GPIO.output(CLOCK_PIN, GPIO.LOW)


# ==========================================
# 16ビットデータ送信
# ==========================================

def send_data(value):

    value &= 0xFFFF

    GPIO.output(LATCH_PIN, GPIO.LOW)

    # 上位8ビット
    shift_out((value >> 8) & 0xFF)

    # 下位8ビット
    shift_out(value & 0xFF)

    GPIO.output(LATCH_PIN, GPIO.HIGH)


# ==========================================
# 白色LED PWM制御
# ==========================================

def set_white_brightness(brightness):

    brightness = max(0, min(255, brightness))

    duty = brightness / 255 * 100

    white_pwm.ChangeDutyCycle(duty)


# 白色LEDを徐々に明るくする
def white_fade_in():

    for i in range(0, 256, 5):

        set_white_brightness(i)
        time.sleep(0.005)

    set_white_brightness(255)


# 白色LEDを徐々に暗くする
def white_fade_out():

    for i in range(255, -1, -5):

        set_white_brightness(i)
        time.sleep(0.005)

    set_white_brightness(0)


# ==========================================
# ① 回転チェイス
# ==========================================

def rotation():

    for i in range(8):

        a = LED[i][0]
        b = LED[i][1]

        value = (1 << a) | (1 << b)

        send_data(value)

        time.sleep(0.15)


# ==========================================
# ② 対向点灯
# ==========================================

def opposite():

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

        send_data(value)

        time.sleep(0.2)


# ==========================================
# ③ 光の残像
# ==========================================

def trail():

    for i in range(8):

        value = 0

        for j in range(3):

            index = (i - j + 8) % 8

            a = LED[index][0]
            b = LED[index][1]

            value |= (1 << a) | (1 << b)

        send_data(value)

        time.sleep(0.12)


# ==========================================
# ④ 奇数・偶数交互点灯
# ==========================================

def alternate():

    for i in range(10):

        value = 0

        for j in range(8):

            if j % 2 == i % 2:

                a = LED[j][0]
                b = LED[j][1]

                value |= (1 << a) | (1 << b)

        send_data(value)

        time.sleep(0.25)


# ==========================================
# ⑤ 色別点滅
# ==========================================

def color_blink():

    colors = [
        RED,
        GREEN,
        YELLOW,
        BLUE
    ]

    for repeat in range(3):

        for color in colors:

            send_data(color)
            time.sleep(0.3)

            send_data(0)
            time.sleep(0.1)


# ==========================================
# ⑥ 2色交互点灯
# ==========================================

def color_alternate():

    for i in range(10):

        send_data(RED | YELLOW)
        time.sleep(0.2)

        send_data(GREEN | BLUE)
        time.sleep(0.2)


# ==========================================
# メインループ
# ==========================================

def main():

    while True:

        # 白色LEDを徐々に明るくする
        white_fade_in()

        # 白色LEDを100%点灯
        set_white_brightness(255)

        # 回転チェイス
        for i in range(5):
            rotation()

        # 対向点灯
        for i in range(5):
            opposite()

        # 残像点灯
        for i in range(5):
            trail()

        # 奇数・偶数点灯
        alternate()

        # 色別点滅
        color_blink()

        # 2色交互
        color_alternate()

        # カラーLED全点灯
        send_data(0xFFFF)
        time.sleep(2)

        # カラーLED全消灯
        send_data(0)

        # 白色LEDを徐々に暗くする
        white_fade_out()

        time.sleep(1)


# ==========================================
# プログラム開始
# ==========================================

try:

    send_data(0)
    set_white_brightness(0)

    main()

except KeyboardInterrupt:

    print("プログラムを停止します")

finally:

    send_data(0)
    set_white_brightness(0)

    white_pwm.stop()
    GPIO.cleanup()
