
import RPi.GPIO as GPIO
import time

DATA = 17
CLOCK = 27
LATCH = 22

GPIO.setmode(GPIO.BCM)

GPIO.setup(DATA, GPIO.OUT)
GPIO.setup(CLOCK, GPIO.OUT)
GPIO.setup(LATCH, GPIO.OUT)

def send(value):
    GPIO.output(LATCH, GPIO.LOW)

    for i in range(15, -1, -1):
        GPIO.output(DATA, (value >> i) & 1)
        GPIO.output(CLOCK, GPIO.HIGH)
        time.sleep(0.001)
        GPIO.output(CLOCK, GPIO.LOW)
        time.sleep(0.001)

    GPIO.output(LATCH, GPIO.HIGH)

try:
    while True:
        print("全LED点灯")
        send(0xFFFF)
        time.sleep(2)

        print("全LED消灯")
        send(0x0000)
        time.sleep(2)

except KeyboardInterrupt:
    pass

finally:
    send(0)
    GPIO.cleanup()
