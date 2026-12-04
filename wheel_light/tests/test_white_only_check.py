from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from wheel_light.drivers.white_led import WhiteLedController
from wheel_light.tests.test_color_led import ShiftRegisterCapture
from wheel_light.tools import white_only_check
from wheel_light.core.white_lighting import WhiteOnlyPattern, load_white_profile, save_white_profile


class WhiteOnlyCheckTests(unittest.TestCase):
    def test_only_white_is_enabled_and_all_outputs_are_cleared_on_exit(self):
        for interrupted in (False, True):
            with self.subTest(interrupted=interrupted), tempfile.TemporaryDirectory() as directory:
                gpio = Mock(BCM=11, BOARD=10, OUT=0, LOW=0, HIGH=1)
                gpio.getmode.return_value = gpio.BOARD
                capture = ShiftRegisterCapture(31, 13, 33)
                gpio.output.side_effect = capture.output
                stop = Mock()
                stop.is_set.return_value = False

                def during_wait(seconds):
                    self.assertEqual(seconds, 10)
                    self.assertTrue(capture.words)
                    self.assertTrue(all(word == 0 for word in capture.words))
                    gpio.PWM.return_value.ChangeDutyCycle.assert_called_with(100)
                    if interrupted:
                        raise KeyboardInterrupt

                stop.wait.side_effect = during_wait

                def open_white(**kwargs):
                    return WhiteLedController(gpio, Path(directory) / 'led.lock', **kwargs)

                with patch.object(white_only_check, 'WhiteLedController', side_effect=open_white), \
                        patch.object(white_only_check, 'load_white_profile', return_value=None), \
                        patch.object(white_only_check.threading, 'Event', return_value=stop), \
                        patch.object(white_only_check.signal, 'signal'), \
                        patch('wheel_light.drivers.lighting_io.time.sleep'):
                    self.assertEqual(white_only_check.main([]), 0)
                self.assertTrue(all(word == 0 for word in capture.words))
                gpio.PWM.assert_called_once_with(12, 1000)
                gpio.PWM.return_value.ChangeDutyCycle.assert_called_with(0)
                gpio.PWM.return_value.stop.assert_called_once()
                gpio.cleanup.assert_called_once_with([31, 13, 33, 12])

    def test_invalid_duration_is_rejected_before_any_gpio_initialization(self):
        for value in ('0', '-1', 'nan', 'inf'):
            with self.subTest(value=value), \
                    patch.object(white_only_check, 'WhiteLedController') as open_white, \
                    patch('sys.stderr'):
                with self.assertRaises(SystemExit) as error:
                    white_only_check.main(['--seconds', value])
                self.assertEqual(error.exception.code, 2)
                open_white.assert_not_called()


class WhiteOnlyCalibrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'white_only.json'
        self.gpio = Mock(BCM=11, BOARD=10, OUT=0, LOW=0, HIGH=1)
        self.gpio.getmode.return_value = self.gpio.BOARD
        self.capture = ShiftRegisterCapture(31, 13, 33)
        self.gpio.output.side_effect = self.capture.output
        self.stop = Mock()
        self.stop.is_set.return_value = False
        sleep = patch('wheel_light.drivers.lighting_io.time.sleep')
        sleep.start()
        self.addCleanup(sleep.stop)
        self.white = WhiteLedController(self.gpio, Path(self.directory.name) / 'led.lock', color_pins=(31, 33))
        self.addCleanup(self.white.close)

    def test_operator_confirms_only_the_candidate_actually_being_held(self):
        answers = iter(('n', 'w'))

        def answer(_):
            result = next(answers)
            self.assertEqual(self.capture.words[-1], 0 if result == 'n' else 0x5555)
            self.gpio.PWM.return_value.ChangeDutyCycle.assert_called_with(100)
            self.assertFalse(self.path.exists())
            return result

        self.assertTrue(white_only_check.calibrate(self.white, self.stop, self.path, answer))
        self.assertEqual(load_white_profile(self.path), WhiteOnlyPattern(0x5555, 255))
        # The reference chase appears before the candidates and keeps WHITE enabled.
        self.assertEqual(self.capture.words[2:18], [3 << (2 * i) for i in range(8)] * 2)

    def test_rejecting_every_candidate_preserves_an_existing_profile(self):
        previous = WhiteOnlyPattern(0xAAAA, 0)
        save_white_profile(previous, self.path)
        answer = Mock(return_value='n')
        self.assertFalse(white_only_check.calibrate(self.white, self.stop, self.path, answer))
        self.assertEqual(answer.call_count, 14)
        self.assertEqual(load_white_profile(self.path), previous)

    def test_quit_and_input_error_do_not_save_an_unconfirmed_pattern(self):
        self.assertFalse(white_only_check.calibrate(self.white, self.stop, self.path, lambda _: 'q'))
        self.assertFalse(self.path.exists())
        with self.assertRaises(EOFError):
            white_only_check.calibrate(self.white, self.stop, self.path, Mock(side_effect=EOFError))
        self.assertFalse(self.path.exists())


if __name__ == '__main__':
    unittest.main()
