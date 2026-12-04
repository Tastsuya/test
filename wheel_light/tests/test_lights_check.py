from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from wheel_light.core.clock import FakeClock
from wheel_light.drivers.color_led import ColorLedController
from wheel_light.drivers.white_led import WhiteLedController
from wheel_light.tests.test_color_led import ShiftRegisterCapture
from wheel_light.tools.lights_check import (
    check_white_combinations, scan_white_channels, white_combination_patterns,
)


class WhiteChannelScanTests(unittest.TestCase):
    def check_scan(self, cancel_at=None, scan=scan_white_channels):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        gpio = Mock(BCM=11, BOARD=10, OUT=0, LOW=0, HIGH=1)
        gpio.getmode.return_value = gpio.BOARD
        capture = ShiftRegisterCapture(31, 13, 33)
        gpio.output.side_effect = capture.output
        clock, stop = FakeClock(), threading.Event()

        def wait(seconds):
            clock.advance(seconds)
            if cancel_at is not None and clock.now() >= cancel_at:
                stop.set()
            return stop.is_set()

        with patch('wheel_light.drivers.lighting_io.time.sleep'), \
                patch('wheel_light.tools.lights_check.time.monotonic', clock.now), \
                patch.object(stop, 'wait', side_effect=wait):
            white = WhiteLedController(gpio, Path(directory.name) / 'led.lock', color_pins=(31, 33))
            self.addCleanup(white.close)
            colors = ColorLedController(lock_gpio=False, lighting_io=white.color_io)
            self.addCleanup(colors.close)
            scan(stop, colors, white, 2)
        self.assertEqual(capture.words[-1], 0)
        gpio.PWM.return_value.ChangeDutyCycle.assert_called_with(0)
        return [word for word in capture.words if word]

    def test_scan_sends_all_sixteen_single_bit_patterns_and_finishes_off(self):
        self.assertEqual(self.check_scan(), [1 << bit for bit in range(16)])

    def test_cancel_stops_the_scan_without_enabling_more_outputs(self):
        self.assertEqual(self.check_scan(cancel_at=3), [1])

    def test_combination_scan_covers_pairs_and_inverted_masks_and_finishes_off(self):
        expected = [0x0080]
        expected.extend(0x0080 | (1 << bit) for bit in range(16) if bit != 7)
        expected.extend(0xFFFF ^ (1 << bit) for bit in range(16))
        self.assertEqual(self.check_scan(scan=check_white_combinations), expected)
        patterns = list(white_combination_patterns())
        self.assertEqual(len(patterns), 33)
        self.assertEqual(len({label for label, _, _ in patterns}), 33)

    def test_cancellation_before_next_combination_does_not_enable_that_pattern(self):
        self.assertEqual(self.check_scan(cancel_at=2.3, scan=check_white_combinations), [])


if __name__ == '__main__':
    unittest.main()
