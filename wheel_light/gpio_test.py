
import RPi.GPIO as GPIO
import time

GPIO.setmode(GPIO.BCM)

pins = [17, 18, 27, 22]

for pin in pins:
    GPIO.setup(pin, GPIO.OUT)

try:
    while True:
        print("GPIOすべてHIGH")

        for pin in pins:
            GPIO.output(pin, GPIO.HIGH)

        time.sleep(5)

        print("GPIOすべてLOW")

        for pin in pins:
            GPIO.output(pin, GPIO.LOW)

        time.sleep(5)

except KeyboardInterrupt:
    pass

finally:
    for pin in pins:
        GPIO.output(pin, GPIO.LOW)

    GPIO.cleanup()
