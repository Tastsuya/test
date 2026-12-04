from gpiozero import LED
from time import sleep

# gpiozeroはBCM番号。物理ピン16・18・22・32に対応する。
leds = [LED(23), LED(24), LED(25), LED(12)]

for led in leds:      # 最初に全部点灯
    led.on()

for led in leds:      # 2秒ごとに1個ずつ消灯
    sleep(2)
    led.off()
