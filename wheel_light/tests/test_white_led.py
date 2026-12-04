import tempfile
import unittest
import importlib.util
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

from wheel_light.drivers.white_led import WhiteLedController
from wheel_light.drivers.color_led import ColorLedController


class WhiteLedTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.lock_path = Path(directory.name) / "led.lock"
        self.gpio = Mock(BCM=11, BOARD=10, OUT=0, LOW=0)

    def open_led(self, mode, **kwargs):
        self.gpio.getmode.return_value = mode
        led = WhiteLedController(self.gpio, self.lock_path, **kwargs)
        self.addCleanup(led.close)
        return led

    def test_board_mode_preserves_reader_and_cleans_only_white_pin(self):
        led = self.open_led(self.gpio.BOARD)
        self.gpio.setmode.assert_not_called()
        self.gpio.PWM.assert_called_once_with(12, 1000)
        led.setWhiteBrightness(255)
        self.gpio.PWM.return_value.ChangeDutyCycle.assert_called_with(100)
        led.setWhiteBrightness(128)
        self.assertAlmostEqual(self.gpio.PWM.return_value.ChangeDutyCycle.call_args.args[0],
                               128 / 255 * 100)
        led.close()
        self.gpio.PWM.return_value.ChangeDutyCycle.assert_called_with(0)
        self.gpio.PWM.return_value.stop.assert_called_once()
        self.gpio.cleanup.assert_called_once_with(12)

    def test_unset_and_bcm_modes_select_gpio18(self):
        for mode in (None, self.gpio.BCM):
            with self.subTest(mode=mode):
                self.gpio.reset_mock()
                led = self.open_led(mode)
                self.gpio.PWM.assert_called_once_with(18, 1000)
                if mode is None:
                    self.gpio.setmode.assert_called_once_with(self.gpio.BCM)
                else:
                    self.gpio.setmode.assert_not_called()
                led.close()

    def test_another_led_program_is_rejected_before_gpio_access(self):
        first = self.open_led(self.gpio.BOARD)
        other_gpio = Mock()
        with self.assertRaisesRegex(RuntimeError, '別のLEDプログラム'):
            WhiteLedController(other_gpio, self.lock_path)
        other_gpio.setup.assert_not_called()
        first.close()
        second = self.open_led(self.gpio.BOARD)
        second.close()

    def test_pwm_initialization_failure_releases_pin_and_lock(self):
        self.gpio.getmode.return_value = self.gpio.BOARD
        self.gpio.PWM.return_value.start.side_effect = RuntimeError('PWM failed')
        with self.assertRaisesRegex(RuntimeError, 'PWM failed'):
            WhiteLedController(self.gpio, self.lock_path)
        self.gpio.cleanup.assert_called_once_with(12)
        self.gpio.PWM.return_value.start.side_effect = None
        self.open_led(self.gpio.BOARD)

    def test_combined_initialization_matches_original_setup_call_for_call(self):
        fake_gpio = ModuleType('RPi.GPIO')
        fake_rpi = ModuleType('RPi')
        fake_rpi.GPIO = fake_gpio
        path = Path(__file__).resolve().parents[1] / 'wheel_led_production.py'
        spec = importlib.util.spec_from_file_location('reference_white_setup', path)
        reference = importlib.util.module_from_spec(spec)
        with patch.dict('sys.modules', {'RPi': fake_rpi, 'RPi.GPIO': fake_gpio}):
            spec.loader.exec_module(reference)
        reference.GPIO = self.gpio
        reference.time = SimpleNamespace(sleep=lambda _: None)

        def hardware_calls():
            return [entry for entry in self.gpio.mock_calls
                    if entry[0] not in ('getmode', 'setmode', 'setwarnings')]

        reference.setup()
        expected = hardware_calls()
        self.gpio.reset_mock()
        with patch('wheel_light.drivers.lighting_io.time.sleep'):
            self.open_led(self.gpio.BCM, color_pins=(31, 33))
        self.assertEqual(hardware_calls(), expected)

    def test_color_borrows_combined_io_without_reinitializing_or_releasing_white(self):
        with patch('wheel_light.drivers.lighting_io.time.sleep'):
            led = self.open_led(self.gpio.BOARD, color_pins=(11, 15))
            setup_calls = list(self.gpio.setup.call_args_list)
            colors = ColorLedController(lock_gpio=False, lighting_io=led.color_io)
            self.addCleanup(colors.close)
            self.assertEqual(self.gpio.setup.call_args_list, setup_calls)
            self.gpio.PWM.assert_called_once_with(12, 1000)
            colors.close()
            self.gpio.cleanup.assert_not_called()
            self.gpio.PWM.return_value.stop.assert_not_called()
            led.setWhiteBrightness(255)
            self.gpio.PWM.return_value.ChangeDutyCycle.assert_called_with(100)
            led.close()
            self.gpio.cleanup.assert_called_once_with([11, 13, 15, 12])
            self.gpio.PWM.return_value.stop.assert_called_once()

    def test_combined_pwm_failure_releases_all_owned_pins_and_the_lease(self):
        self.gpio.getmode.return_value = self.gpio.BOARD
        self.gpio.PWM.return_value.start.side_effect = RuntimeError('PWM failed')
        with patch('wheel_light.drivers.lighting_io.time.sleep'):
            with self.assertRaisesRegex(RuntimeError, 'PWM failed'):
                WhiteLedController(self.gpio, self.lock_path, color_pins=(11, 15))
            self.gpio.cleanup.assert_called_once_with([11, 13, 15, 12])
            self.gpio.PWM.return_value.start.side_effect = None
            self.open_led(self.gpio.BOARD, color_pins=(11, 15))

    def test_active_warning_cancellation_keeps_shared_white_pwm_available(self):
        from wheel_light.tests.test_color_led import ShiftRegisterCapture
        self.gpio.HIGH = 1
        capture = ShiftRegisterCapture(31, 13, 33)
        self.gpio.output.side_effect = capture.output
        with patch('wheel_light.drivers.lighting_io.time.sleep'):
            led = self.open_led(self.gpio.BOARD, color_pins=(31, 33))
            colors = ColorLedController(lock_gpio=False, lighting_io=led.color_io)
            self.addCleanup(colors.close)
            self.assertEqual(capture.latched.get(timeout=1), 0)
            colors.set_alert(white_led=led)
            self.assertEqual(capture.latched.get(timeout=1), 0)
            self.assertEqual(capture.latched.get(timeout=2), 3)
            worker = colors._pattern_thread
            colors.set_on(False)
            led.setWhiteBrightness(255)
            self.assertFalse(worker.is_alive())
            self.assertEqual(capture.words[-1], 0)
            self.gpio.PWM.return_value.ChangeDutyCycle.assert_called_with(100)
            self.gpio.PWM.return_value.stop.assert_not_called()
            self.gpio.cleanup.assert_not_called()
            self.gpio.PWM.assert_called_once_with(12, 1000)


if __name__ == '__main__':
    unittest.main()
