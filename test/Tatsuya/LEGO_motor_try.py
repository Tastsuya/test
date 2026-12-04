
from buildhat import Motor

# Build HATのポートAに接続したモーター
motor = Motor('A')

try:
    print("90度回転します")

    # 正方向に90度回転
    motor.run_for_degrees(360, speed=20)

    motor.stop()
    print("回転完了")

except KeyboardInterrupt:
    motor.stop()
    print("プログラムを終了しました")

finally:
    motor.stop()