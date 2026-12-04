from buildhat import Motor
import time

motor = Motor("A")

SPEED = 20
TIME = 5

try:
    print("モーター駆動開始")

    motor.start(speed=SPEED)
    time.sleep(TIME)

finally:
    motor.stop()
    print("モーター停止")
